"""Terminal-outcome classification for a finished job run.

A job's persisted ``status`` is binary — ``"success"`` for exit 0, ``"failed"``
for anything else (``app.cli.commands.run_job_cmd._spawn_and_wait``). That was
fine while a job's child was an ordinary script whose non-zero exit meant "this
broke". It stopped being fine once most jobs became scheduled Claude runs driven
by fleet-config's ``skills/_lib/scheduled_runner.py``, which spends a whole
block of exit codes distinguishing *why* a run did not report success — and
four of those codes do not mean failure at all. They mean **the adapter could
not establish whether the run delivered**, which is a different fact and the one
the global rule insists must be its own state rather than folded into a
neighbour.

Rendering those as ``failed`` produced the false alarms: healthy runs
that had committed, pushed and posted to Telegram showed red, and the one
genuinely failed job among them was camouflaged by the fakes.

So this module adds a third outcome, ``unconfirmed``, derived from the exit code
at read time. Derived, not persisted: historical run records — the ones already
on disk showing red — re-render correctly without a migration, and ``status``
keeps meaning exactly what it has always meant for every consumer that has not
been taught the new vocabulary.

**Provenance of the table below.** These codes are *defined* by fleet-config's
``skills/_lib/scheduled/run_outcome.py`` (its ``RunState`` enum);
this is a reader's copy, which is why
``tests/unit/jobs/test_jobs_outcome.py::test_exit_code_table_matches_scheduled_runner``
parses that file (when the sibling fleet-config checkout is present) and fails
if it grows a code this table does not name. A new upstream code would otherwise
land here silently as a generic failure — the drift the issue asked to prevent.
``test_exit_code_outcomes_match_scheduled_runner_verdicts`` goes one further and
pins each row's outcome against the ``❓``/``❌`` verdict the adapter prints for
that code.

**Job-declared codes.** That table is global and belongs to the
adapter. A job's *own* child can also exit non-zero on purpose: life-os's
nightly email sweep exits 3 when it has mail to sweep but no desktop to start
Outlook on. A job declares that in its config entry
(``"exit_outcomes": {"3": "deferred"}``), and :func:`run_outcome` takes the
declaration as an argument. It is per job, never global, because reading
"3 = deferred" into every job would soften other jobs' plain failures.
``deferred`` is neither success nor failure. It raises no failure alert, stays
out of the success-rate denominator and off the Board's attention column, and
the job card draws it as its own muted state.
"""

from __future__ import annotations

from typing import Any, Dict, Mapping, Optional, Tuple

#: A run the adapter confirmed delivered.
OUTCOME_SUCCESS = "success"
#: A run that demonstrably did not deliver.
OUTCOME_FAILED = "failed"
#: A run whose delivery nobody established — it may well have succeeded.
OUTCOME_UNCONFIRMED = "unconfirmed"
#: A run whose child declined the work on purpose, signalled by an exit code
#: its job declared. Neither success nor failure.
OUTCOME_DEFERRED = "deferred"

#: The outcomes a job may declare for its own exit codes. ``success`` is left
#: out on purpose: a child that succeeded should exit 0.
DECLARABLE_OUTCOMES = frozenset({OUTCOME_DEFERRED})

# exit code -> (outcome, one-line reason). Wording condensed from the verdict
# headlines ``run_outcome.status_line`` prints beside each code, so a job card
# and its own log agree. Codes absent here (a child's own exit code, e.g. a
# plain `1`) carry no reason and stay whatever ``status`` said. Consulted only
# for a job that runs the adapter (``run_outcome``'s ``adapter_run``): the
# same numbers from any other script are that script's own.
_EXIT_CODES: Dict[int, Tuple[str, str]] = {
    0: (OUTCOME_SUCCESS, ""),
    2: (OUTCOME_FAILED, "the scheduled-run adapter rejected its own arguments"),
    114: (
        OUTCOME_UNCONFIRMED,
        "cancellation not confirmed — owned descendants could not be verified",
    ),
    115: (OUTCOME_FAILED, "required tools were unavailable"),
    116: (OUTCOME_FAILED, "the model was unavailable"),
    117: (OUTCOME_FAILED, "authentication was unavailable"),
    # Unconfirmed, not failed: the adapter prints `❓ not confirmed` for
    # 118 because work outliving the provider says nothing about whether the
    # run delivered. The exit code alone cannot say which of its two causes
    # fired, so the reason points at the verdict line rather than guessing.
    118: (
        OUTCOME_UNCONFIRMED,
        "work still unfinished when the provider exited (open tools/children "
        "or owned descendants still running) — the log's verdict line names "
        "which",
    ),
    119: (
        OUTCOME_FAILED,
        "transient upstream API error (5xx) — the run never got going; an "
        "API-side fault, not a fault in the job",
    ),
    120: (
        OUTCOME_FAILED,
        "the run invoked no tools at all — the skill never started",
    ),
    121: (
        OUTCOME_UNCONFIRMED,
        "the delivery check could not confirm this run delivered anything",
    ),
    122: (
        OUTCOME_UNCONFIRMED,
        "the completion stream was truncated — the run was cut off mid-flight "
        "and delivery was never verified",
    ),
    123: (
        OUTCOME_FAILED,
        "the run reported it delivered no work — see its final report for "
        "which delivery assertion failed",
    ),
    124: (
        OUTCOME_FAILED,
        "stalled — no stream activity for long enough that the watchdog "
        "killed it",
    ),
    125: (
        OUTCOME_FAILED,
        "background tasks were killed after timeout — the run likely ended "
        "its turn with agents still in flight",
    ),
    127: (OUTCOME_FAILED, "the agent failed to start"),
    130: (OUTCOME_FAILED, "cancelled — the owned process tree was stopped"),
}

# A run this launcher itself ended or found dead. Whatever exit code such a
# record carries was produced by a torn-down process, not by the adapter's
# verdict chain, so it can never be read as "not confirmed" — we know exactly
# what happened to it, and it is not success.
# The record fields that mean "the launcher stopped this run", not "the
# adapter failed". Public because src.jobs.history.index persists exactly these
# as index columns so a search hit classifies the same way —
# one source of truth rather than two tuples that can drift apart.
LAUNCHER_TERMINATED_FIELDS = ("killed", "watchdog", "reaped")
_LAUNCHER_TERMINATED_FIELDS = LAUNCHER_TERMINATED_FIELDS


def classify_exit_code(exit_code: Optional[int]) -> Optional[Tuple[str, str]]:
    """``(outcome, reason)`` for a known adapter exit code, else ``None``.

    ``None`` for an unrecognised code (including ``None`` itself, which is what
    a reaped run carries) — the caller keeps whatever ``status`` already said
    rather than inventing a verdict for a code nobody defined.
    """
    if not isinstance(exit_code, int) or isinstance(exit_code, bool):
        return None
    return _EXIT_CODES.get(exit_code)


def _declared_outcome(
    exit_code: Any, exit_outcomes: Optional[Mapping[int, str]]
) -> Optional[str]:
    """The outcome ``exit_outcomes`` declares for ``exit_code``, else ``None``."""
    if not exit_outcomes:
        return None
    if not isinstance(exit_code, int) or isinstance(exit_code, bool):
        return None
    declared = exit_outcomes.get(exit_code)
    return declared if declared in DECLARABLE_OUTCOMES else None


def run_outcome(
    record: Mapping[str, Any],
    exit_outcomes: Optional[Mapping[int, str]] = None,
    *,
    adapter_run: bool,
) -> Tuple[Optional[str], Optional[str]]:
    """``(outcome, reason)`` for one run record.

    ``adapter_run`` says whether the run's job runs the scheduled-run adapter
    (:func:`src.jobs.run.adapter_job.job_runs_adapter`). The table above is the
    adapter's vocabulary, so for any other job it is not consulted: a plain
    script's exit 2 is its own, and the record keeps its ``status`` with no
    reason. The argument is required so a new caller must answer it.

    ``outcome`` is a superset of ``status``: it equals ``status`` for every
    record except a ``failed`` one whose exit code says the adapter never
    established delivery, which becomes :data:`OUTCOME_UNCONFIRMED`, or whose
    exit code the run's own job declares in ``exit_outcomes``, which
    becomes the declared outcome. Non-terminal statuses (``running`` /
    ``pending`` / ``queued``) pass straight through, so a run in flight is
    never re-labelled.

    ``reason`` is the exit code's one-liner whenever the code is a known one —
    including for codes that stay ``failed``, because "stalled" and "invoked no
    tools" are worth naming on the card rather than leaving to a log dive.
    """
    status = record.get("status")
    exit_code = record.get("exit_code")
    declared = _declared_outcome(exit_code, exit_outcomes)
    if declared is not None and status == OUTCOME_FAILED and not any(
        record.get(field) for field in _LAUNCHER_TERMINATED_FIELDS
    ):
        # The job's declaration wins over the adapter's table because it is
        # the more specific statement about this child's code. A run the
        # launcher killed, watchdogged or reaped is still a failure: its code
        # came from a torn-down tree, not from the child's own choice.
        return declared, f"exit {exit_code} is declared {declared} by this job"
    classified = classify_exit_code(exit_code) if adapter_run else None
    if classified is None:
        return status, None
    outcome, reason = classified
    if status != OUTCOME_FAILED:
        # Only a "failed" verdict is reinterpretable. A success stays a
        # success, and a run still in flight has no terminal outcome yet.
        return status, reason or None
    if any(record.get(field) for field in _LAUNCHER_TERMINATED_FIELDS):
        return OUTCOME_FAILED, reason or None
    if outcome == OUTCOME_UNCONFIRMED:
        return OUTCOME_UNCONFIRMED, reason or None
    return OUTCOME_FAILED, reason or None

"""Reconciliation for stranded ``running``/``pending`` job run records.

A run record is written as ``status: "running"`` before the child spawns and
only reaches a terminal status once the executor's own ``_finalize_run``
(:mod:`app.cli.commands.run_job_cmd`) runs after ``proc.wait()`` returns. If
the *executor itself* dies first — interrupt, reboot, OOM, a parent shell
killing its process tree — nothing ever finalises the record and it stays
``"running"`` forever, even though the child it was tracking is long gone.

This automates what the webapp's kill route already does by hand for that
exact case (``docs/jobs/jobs-tab.md`` "Stuck-run kill": *"If the executor has
already exited (orphan pid), the route still finalises the record — the UI
is the authoritative 'is this run done?' surface"*) — it does not invent a
new recovery story, just removes the requirement that a human notice and tap
Kill.

Every non-terminal record in the job's history is checked, not just the
latest — an older "running" record superseded by a newer run is invisible to
every *behavioural* consumer (mutex/streak/run-button all read only the
latest run), but it's still a lie if a user opens that specific historical
run's detail view, so it gets cleaned up too. ``list_runs`` already reads the
whole history on every poll for stats, so this doesn't add I/O beyond what a
poll already pays for.

Two entry points, split so a caller mid-way through an admission decision
never triggers a re-entrant mutex-queue spawn off stale information:

- :func:`finalize_dead_runs` — pid-liveness check + terminal write only.
  Used by ``src.jobs.run.queue.mutex_collision``, which is itself in the middle
  of deciding whether a *different* job may fire; draining the queue from
  there could spawn a sibling before the rest of that same collision sweep
  has re-checked it.
- :func:`reap_stranded_runs` — the above, plus draining the job's mutex
  queue once if anything was reaped. Safe from a pure read/refresh context
  that isn't deciding an admission itself:
  ``src.jobs.history.snapshot.compute_job``, the one walk behind the ``/api/jobs``
  and ``/api/board`` polls, rebuilt by a tick only while those polls
  are asking, and a single-job ``_decorate_job``. Still lazy-on-read in
  spirit (:func:`src.app_runtime.prune_dead`): nobody polling, nothing reaped.

The reconciler discovers a death lazily — sometimes hours after the process
actually exited (for example when the machine had no live user session to poll
``/api/jobs`` for 14+ hours). So ``finished_at`` is never stamped as "now" —
that would fold a phantom multi-hour duration into the job's P50/P95. Instead
:func:`_evidence_finished_at` prefers ``output.log``'s last-write mtime, the
one signal every job kind already produces regardless of its script's own log
format. When no usable evidence exists, the true end time is recorded as its
own state (``end_time_unknown: True``) rather than guessed — no
``finished_at``/``duration_seconds`` is written at all, which is also what
keeps :func:`src.jobs.history.stats._duration_for` (and therefore the percentile
pool) from counting a run whose duration was never actually measured.
"""

from __future__ import annotations

import logging
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from src.diagnostics import is_pid_alive
from src.jobs.history.history import (
    list_runs,
    parse_stamp,
    read_run,
    runs_dir,
    write_run_json_if,
)
from src.jobs.history.stats import invalidate_stats_cache
from src.jobs.registry.config import Job, load_jobs
from src.jobs.run.pre_start import CHAIN_DUE, PreStart
from src.jobs.run.pre_start import FIELD as PRE_START_FIELD
from src.jobs.run.run_status import RunStatus, is_active, run_status
from src.webapp_config import load_webapp_config

logger = logging.getLogger(__name__)


def _evidence_finished_at(
    run_dir: Path, started_at: Optional[str]
) -> Tuple[Optional[str], Optional[float]]:
    """Best-effort real end time for a run whose executor never finalised it.

    Prefers ``output.log``'s last-modified time — the closest thing to "when
    the dead process last did something" that's available for every job kind,
    unlike a job-specific final log line. Rejected (treated as no evidence)
    when it predates ``started_at``: a stale/untouched log from a run that
    crashed before writing anything is not evidence of anything past its own
    start.

    Returns ``(finished_at_iso, duration_seconds)``, both ``None`` when no
    usable evidence exists — the caller records that as its own
    ``end_time_unknown`` state rather than fabricating a value.
    """
    log_path = run_dir / "output.log"
    try:
        mtime = log_path.stat().st_mtime
    except OSError:
        return None, None
    finished = datetime.fromtimestamp(mtime)
    if isinstance(started_at, str):
        try:
            started = datetime.fromisoformat(started_at)
        except ValueError:
            return None, None
        if finished < started:
            return None, None
        duration = (finished - started).total_seconds()
    else:
        duration = None
    return finished.isoformat(timespec="seconds"), duration


# A "pending" record's pid should land within seconds of the executor
# spawning — `write_run_json(run_dir, pid=proc.pid, ...)` in
# `app/cli/commands/run_job_cmd.py` runs right after `Popen` returns. But
# two early-exit paths there (unknown job id, bad `--params`) return
# *before* that write, and `spawn_run_job_detached`'s
# `subprocess.Popen(["cmd", "/c", "start", ...])` returns cmd.exe's own
# transient pid and exits 0 whether or not the executor ever launched, so
# nothing else notices either. A "pending" record still pid-less after
# this many seconds is provably never going to get one — age it out
# rather than leaving it to wedge its mutex group forever.
_PENDING_NO_PID_GRACE_SECONDS = 120.0


def _is_unfinalised(record: Dict[str, Any]) -> bool:
    """True while nothing has finalised ``record``: still ``running``/``pending``
    and no ``exit_code`` yet. Evaluated under the run lock, against the record
    on disk, so a finalise that landed after the reaper's read wins."""
    return is_active(record) and record.get("exit_code") is None


def _is_pidless_pending(record: Dict[str, Any]) -> bool:
    return (
        _is_unfinalised(record)
        and run_status(record) is RunStatus.PENDING
        and not isinstance(record.get("pid"), int)
    )


def _executor_still_running(record: Dict[str, Any]) -> bool:
    """True when the executor that owns ``record`` is provably still alive.

    A short job's child exits long before the executor writes its exit code,
    so a dead child alone does not make a run stranded. Records without an
    ``executor_pid`` (written before the executor recorded one) keep the
    child-only rule: with no executor to observe, there is nothing to defer to.
    """
    executor_pid = record.get("executor_pid")
    if not isinstance(executor_pid, int) or executor_pid <= 0:
        return False
    return is_pid_alive(executor_pid, record.get("executor_create_time"))


def _log_reap_skipped(job: Job, run_id: Any) -> None:
    logger.info(
        f"ℹ️ reap skipped for {job.id}/{run_id}: the executor finalised or "
        f"advanced the run after the reaper read it"
    )


def _notify_reaped_failure(
    job: Job, run_dir: Path, *, exit_code: Optional[int]
) -> None:
    """Page for a run this reconciler just finalised as failed."""
    # Imported here, not at module scope: ``src.notifications`` reaches the
    # ``src.jobs`` package (and, through ``src.chief.events.job_failed``, the board
    # that imports it), and the package ``__init__`` loads this module — a
    # top-level import closes that loop for whichever of them loads first.
    from src.notifications import notify_failure

    try:
        cfg = load_webapp_config()
    except Exception as exc:  # noqa: BLE001 — reap must keep going regardless
        logger.warning(f"⚠️  reap notify: could not load webapp config: {exc}")
        return
    notify_failure(
        cfg, job, run_dir,
        status=RunStatus.FAILED,
        exit_code=exit_code,
        reaped=True,
    )


def _reap_pidless_pending(
    job: Job, record: Dict[str, Any]
) -> Optional[Dict[str, Any]]:
    """Finalise a ``pending`` record that aged past
    :data:`_PENDING_NO_PID_GRACE_SECONDS` without ever getting a pid.

    Only ``pending`` is in scope — a ``running`` record always has a pid
    by construction (the same write that flips status to ``running`` sets
    it), so a pid-less ``running`` record is an unexpected shape this
    deliberately leaves alone rather than reaping on a guess.
    """
    if run_status(record) is not RunStatus.PENDING:
        return None
    started_at = record.get("started_at")
    if not isinstance(started_at, str):
        return None
    try:
        age = (datetime.now() - datetime.fromisoformat(started_at)).total_seconds()
    except ValueError:
        return None
    if age < _PENDING_NO_PID_GRACE_SECONDS:
        return None

    run_id = record.get("run_id")
    if not run_id:
        return None
    run_dir = runs_dir(job.id) / str(run_id)

    if not write_run_json_if(
        run_dir,
        _is_pidless_pending,
        status=RunStatus.FAILED,
        reaped=True,
        never_started=True,
        end_time_unknown=True,
        **{PRE_START_FIELD: PreStart.SPAWN_ERROR, CHAIN_DUE: True},
    ):
        _log_reap_skipped(job, run_id)
        return None
    invalidate_stats_cache(job.id)
    logger.info(
        f"🧟 reaped stranded run {job.id}/{run_id} "
        f"(pending {age:.0f}s with no pid ever recorded — never started)"
    )

    _notify_reaped_failure(job, run_dir, exit_code=None)

    return read_run(run_dir)


def _reap_one(job: Job, record: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Finalise a single non-terminal ``record`` if its pid is provably dead.

    No-ops (returns ``None``) whenever liveness can't be established with
    confidence:

    - no ``pid`` is recorded yet and the record hasn't aged past
      :data:`_PENDING_NO_PID_GRACE_SECONDS` (the tiny window between the
      record being written and the pid being persisted — leave it, the
      next read will see the pid once it lands); past that grace,
      delegates to :func:`_reap_pidless_pending`,
    - the pid is alive, or looks alive and we have no ``pid_create_time`` to
      rule out reuse (a genuinely long-running job must never be reconciled
      out from under itself — Windows recycles pids, so a bare
      ``pid_exists()`` isn't enough once we have a hint to check against),
    - the child is dead but the executor that spawned it is still alive: it
      is about to write the exit code (:func:`_executor_still_running`).

    On a confirmed-dead pid, writes terminal fields mirroring the kill
    route: ``status: "failed"``, ``finished_at``/``duration_seconds`` when
    real evidence exists (:func:`_evidence_finished_at`) or ``end_time_unknown:
    True`` when it doesn't, marked ``reaped: True`` rather than ``killed:
    True`` (this was never killed, we just lost track of it) — invalidates
    the stats cache, and fires the same failure alert a normal
    finalise would, since nobody was told about this failure the moment it
    actually happened.

    The write re-checks the record under the run lock and is skipped when the
    executor finalised (or advanced) the run since ``record`` was read: a
    short job's pid is dead because it *finished*, and the executor's own
    exit code must not be overwritten with ``failed``.
    """
    pid = record.get("pid")
    if not isinstance(pid, int) or pid <= 0:
        return _reap_pidless_pending(job, record)
    if is_pid_alive(pid, record.get("pid_create_time")):
        return None

    run_id = record.get("run_id")
    if not run_id:
        return None
    if _executor_still_running(record):
        logger.info(
            f"ℹ️ reap deferred for {job.id}/{run_id}: child pid={pid} has "
            f"exited but its executor (pid={record.get('executor_pid')}) is "
            f"still running and will finalise the run"
        )
        return None
    run_dir = runs_dir(job.id) / str(run_id)

    finished_at, duration_seconds = _evidence_finished_at(
        run_dir, record.get("started_at")
    )
    fields: Dict[str, Any] = {"status": RunStatus.FAILED, "reaped": True}
    if finished_at is not None:
        fields["finished_at"] = finished_at
        fields["duration_seconds"] = duration_seconds
    else:
        fields["end_time_unknown"] = True

    if not write_run_json_if(run_dir, _is_unfinalised, **fields):
        _log_reap_skipped(job, run_id)
        return None
    invalidate_stats_cache(job.id)
    logger.info(
        f"🧟 reaped stranded run {job.id}/{run_id} "
        f"(pid={pid} confirmed dead, executor never finalised, "
        f"end_time={'confirmed' if finished_at else 'unknown'})"
    )

    _notify_reaped_failure(job, run_dir, exit_code=record.get("exit_code"))

    return read_run(run_dir)


def finalize_dead_runs(
    job: Job, runs: Optional[List[Dict[str, Any]]] = None
) -> List[Dict[str, Any]]:
    """Reap every ``job`` run stuck ``running``/``pending`` with a provably
    dead pid. Does not touch the mutex queue. Returns the reaped records
    (empty when nothing needed reaping).

    ``runs`` is the job's :func:`list_runs` when the caller has just read it,
    so a snapshot walk reads each ``run.json`` once instead of twice; each
    candidate is re-checked on disk before it is written either way.
    """
    reaped: List[Dict[str, Any]] = []
    for record in list_runs(job.id) if runs is None else runs:
        if not is_active(record):
            continue
        updated = _reap_one(job, record)
        if updated is not None:
            reaped.append(updated)
    return reaped


def _holds_group(record: Dict[str, Any], *, is_latest: bool) -> bool:
    """True while ``record`` occupies its mutex group.

    A released run reads ``queued`` until its executor starts, so it counts for
    the never-started grace from its release. An older ``running`` record with
    no pid is one the reaper can never verify, so it must not hold the group
    for good.
    """
    status = run_status(record)
    if status is RunStatus.QUEUED:
        released = parse_stamp(record.get("released_at"))
        return (
            released is not None
            and (datetime.now() - released).total_seconds() < _PENDING_NO_PID_GRACE_SECONDS
        )
    if status is RunStatus.RUNNING:
        return is_latest or isinstance(record.get("pid"), int)
    return is_active(record)


def group_holder(jobs: List[Job], group: str) -> Optional[str]:
    """The id of a job with a live run in ``group``, or ``None`` when it is free.

    Every run counts, not only the latest: a failed start can be newer than
    the same job's run that is still going.
    """
    for job in jobs:
        if job.mutex_group != group:
            continue
        finalize_dead_runs(job)
        for index, record in enumerate(list_runs(job.id)):
            if _holds_group(record, is_latest=index == 0):
                return job.id
    return None


def _fire_due_chains(job: Job, records: List[Dict[str, Any]]) -> None:
    """Fire ``on_failure`` once for each reaped run that never started.

    The mark is claimed under the run lock, so two sweeps cannot both fire it,
    and a run reaped in the middle of an admission (which must spawn nothing)
    is picked up by the next sweep.
    """
    from src.jobs.run.queue import fire_chain  # local: same cycle as below

    for record in records:
        if record.get(CHAIN_DUE) is not True or not record.get("run_id"):
            continue
        run_dir = runs_dir(job.id) / str(record["run_id"])
        if write_run_json_if(run_dir, lambda r: r.get(CHAIN_DUE) is True, **{CHAIN_DUE: False}):
            fire_chain(job, RunStatus.FAILED)


def reap_stranded_runs(
    job: Job, runs: Optional[List[Dict[str, Any]]] = None
) -> List[Dict[str, Any]]:
    """:func:`finalize_dead_runs`, then fire the ``on_failure`` chain of
    every reaped run that never started, then drain ``job``'s mutex queue once
    if anything was reaped.

    A reconciled record that was holding a mutex group must drain it too —
    the dead executor will never drain it (``release_group``),
    so a queued sibling would otherwise stay wedged behind a finalisation
    that's never coming. One drain call is enough regardless of how many
    stranded records were found: it pops exactly one queued entry, same as
    every other finalisation path (a longer queue drains one entry per
    future finalise, same as always). Only call this from a context that
    isn't itself mid-way through deciding whether another job may fire (see
    module docstring) — ``mutex_collision`` uses the drain-less
    :func:`finalize_dead_runs` instead.
    """
    runs = list_runs(job.id) if runs is None else runs
    reaped = finalize_dead_runs(job, runs)
    _fire_due_chains(job, [*reaped, *runs])
    if reaped and job.mutex_group:
        # Local import avoids a src.jobs.run.queue <-> src.jobs.run.reap import cycle
        # (src.jobs.run.queue.mutex_collision imports finalize_dead_runs from here)
        # — same pattern as write_run_json's local jobs_index import.
        from src.jobs.run.queue import drain_mutex_queue

        drain_mutex_queue(job.mutex_group)
    return reaped


def reap_stranded_runs_all(
    jobs: Optional[List[Job]] = None,
) -> Dict[str, List[Dict[str, Any]]]:
    """Sweep every job for stranded records.

    ``reap_stranded_runs`` is otherwise lazy-on-read — it only runs when
    ``GET /api/jobs`` or the Board's ``jobs_attention`` happen to be polled.
    A checkout nobody looks at can leave a stranded record un-finalised (and
    its failure alert un-sent) indefinitely: a spawn failure from a stale
    ``script_path`` (the fleet-config skill-relocation commit, 2026-06-18)
    sat unreaped for over two months until something finally polled it,
    firing a failure alert that read as live but was two months stale.
    Mirrors the missed-fire coverage fix for the same "nothing looked when nobody was
    looking" shape, applied here to reaping instead of missed-fire coverage
    — see the background tick in ``app/webapp/server.py``.

    Continues past any single job's error rather than letting one bad
    job's history abort the sweep; never raises.

    Returns ``{job_id: [reaped_record, ...]}`` for jobs that had something
    to reap (empty dict when nothing needed reaping).
    """
    jobs = load_jobs().jobs if jobs is None else jobs
    result: Dict[str, List[Dict[str, Any]]] = {}
    for job in jobs:
        try:
            found = reap_stranded_runs(job)
        except Exception as exc:  # noqa: BLE001 — sweep must keep going
            logger.warning(f"⚠️  reap sweep failed for job {job.id}: {exc}")
            continue
        if found:
            result[job.id] = found
    return result

"""The run-history half of schedule coverage: did the expected runs happen?

:func:`behavioural_coverage` enumerates a calendar schedule's recent
slots and matches each against a run record; :func:`frequent_silence` judges
the dense ``minutes`` / ``hourly`` cadences by the age of their newest run.
Both answer "unknown" with a reason when the history cannot say. The verdict
they feed, and the never-flag rules, live in :mod:`src.jobs.schedule.coverage`.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple

from src.jobs.history import history as jobs_history
from src.jobs.registry.config import Job
from src.jobs.run.run_status import RunStatus
from src.jobs.schedule.next_fire import FREQUENT_SCHEDULE_TYPES, upcoming_fires

logger = logging.getLogger(__name__)

# How far back the behavioural half looks. Three days covers a daily job's
# last few slots and a weekly job's slot without dragging in history the
# 20-run / 30-day retention may already have pruned.
COVERAGE_WINDOW_DAYS = 3
# A slot is only "missed" once this much wall-clock has passed without a run
# record — Task Scheduler routinely starts a task tens of seconds late, and a
# machine waking from sleep can be minutes late.
MISSED_FIRE_GRACE_SECONDS = 900.0
# A run may legitimately be stamped slightly *before* its nominal slot
# (schtasks fires, the executor stamps the run, clocks round differently).
MISSED_FIRE_EARLY_TOLERANCE_SECONDS = 90.0
# A ``minutes`` / ``hourly`` job is silent once this many intervals passed with
# no run: one is routinely lost to a reboot or a wake from sleep.
FREQUENT_MISSED_INTERVALS = 2


def _no_history_detail() -> str:
    """The honest "cannot establish" line for a job with zero run records.

    Two materially different diagnoses, so two messages:

    * The run-history store holds no per-job history at all — either the
      directory is absent or nothing has ever been recorded under it. That is
      the git-worktree shape that caused the false alerts, and naming the
      resolved path is the breadcrumb that identifies the stray checkout on
      sight, since :data:`src.jobs.history.history.JOBS_RUNS_DIR` is derived from the
      module's own ``PROJECT_ROOT``.
    * The store is live for other jobs but has nothing for this one.

    Either way the verdict is ``unknown`` — this only picks the wording.
    """
    store = jobs_history.JOBS_RUNS_DIR
    try:
        populated = any(child.is_dir() for child in store.iterdir())
    except OSError:
        populated = False
    if populated:
        return (
            "no run history for this job — a missed fire and a missing "
            "history are indistinguishable"
        )
    return f"no run history at all under {store} — coverage not established"


def queue_wait_seconds(record: Dict[str, Any]) -> Optional[int]:
    """How long a run waited between its fire and its start, once that wait
    exceeds :data:`MISSED_FIRE_GRACE_SECONDS`; ``None`` otherwise."""
    fired = jobs_history.fired_at(record)
    if fired is None:
        return None
    started = jobs_history.parse_stamp(record.get("started_at"))
    waited = (started - fired).total_seconds()
    return int(waited) if waited > MISSED_FIRE_GRACE_SECONDS else None


def behavioural_coverage(
    job: Job,
    *,
    now: Optional[datetime] = None,
    window_days: int = COVERAGE_WINDOW_DAYS,
    grace_seconds: float = MISSED_FIRE_GRACE_SECONDS,
) -> Tuple[List[datetime], Optional[str]]:
    """The behavioural half's verdict: ``(missed fires, unknown reason)``.

    Exactly one of the two is ever meaningful. ``(missed, None)`` is an
    established answer — the run history was usable and these slots are
    genuinely uncovered (``[]`` meaning "all covered", or nothing to check).
    ``([], reason)`` means the question could not be answered at all, and the
    caller must report ``unknown`` rather than either passing or failing the
    job (see the module docstring's never-flag rules).

    Missed slots are oldest first. Both lists are empty for the dense
    :data:`~src.jobs.schedule.next_fire.FREQUENT_SCHEDULE_TYPES`, for a schedule with
    no computable fires, and whenever the usable window collapses — the
    window is clamped by ``added_at`` and by the oldest retained run once
    history is at its :data:`~src.jobs.history.history.MAX_RUNS_PER_JOB` cap. Those
    are not ``unknown``: nothing was expected, so nothing is unestablished.
    """
    if job.schedule.type in FREQUENT_SCHEDULE_TYPES:
        return [], None
    now = now or datetime.now()
    deadline = now - timedelta(seconds=grace_seconds)
    window_start = now - timedelta(days=window_days)

    added = jobs_history.parse_stamp(job.added_at)
    if added is not None and added > window_start:
        window_start = added

    runs = jobs_history.list_runs(job.id)  # newest first
    fired = sorted(
        stamp for record in runs
        if (stamp := jobs_history.fired_at(record)) is not None
    )
    # History is capped, so an absent record older than the oldest retained
    # run proves nothing — it may simply have been pruned.
    if len(runs) >= jobs_history.MAX_RUNS_PER_JOB and fired:
        oldest = fired[0]
        if oldest > window_start:
            window_start = oldest

    if deadline <= window_start:
        return [], None

    fires = upcoming_fires(job.schedule, start=window_start, end=deadline)
    if not fires:
        return [], None
    if not runs:
        # Slots elapsed and not one run record exists to check them against.
        # "Never fired" and "no history here to read" look identical from
        # here, so neither is claimed.
        detail = _no_history_detail()
        logger.debug(f"coverage for {job.id} not established: {detail}")
        return [], detail

    early = timedelta(seconds=MISSED_FIRE_EARLY_TOLERANCE_SECONDS)
    late = timedelta(seconds=grace_seconds)
    missed: List[datetime] = []
    for fire in fires:
        covered = any(fire - early <= s <= fire + late for s in fired)
        if not covered:
            missed.append(fire)
    return missed, None


def frequent_silence(
    job: Job, *, now: Optional[datetime] = None
) -> Tuple[Optional[str], Optional[str]]:
    """``(silence, unknown reason)`` for a ``minutes`` / ``hourly`` job.

    ``(None, None)`` means it is keeping up, or nothing is expected yet, or
    the schedule is not a dense one. ``silence`` says since when no run was
    recorded; ``unknown reason`` that the history could not answer.
    """
    schedule = job.schedule
    if schedule.type not in FREQUENT_SCHEDULE_TYPES:
        return None, None
    now = now or datetime.now()
    unit = "minutes" if schedule.type == "minutes" else "hours"
    tolerance = timedelta(
        **{unit: int(schedule.every) * FREQUENT_MISSED_INTERVALS}
    ) + timedelta(seconds=MISSED_FIRE_GRACE_SECONDS)
    added = jobs_history.parse_stamp(job.added_at)
    if added is not None and now - added <= tolerance:
        return None, None
    runs = jobs_history.list_runs(job.id)
    if not runs:
        return None, _no_history_detail()
    # Task Scheduler ignores fires while one is still running.
    busy = (RunStatus.PENDING, RunStatus.RUNNING)
    if any(record.get("status") in busy for record in runs):
        return None, None
    stamps = [
        stamp
        for record in runs
        for key in ("started_at", "finished_at")
        if (stamp := jobs_history.parse_stamp(record.get(key))) is not None
    ]
    if not stamps:
        return None, "run records carry no timestamp — coverage not established"
    last = max(stamps)
    if now - last <= tolerance:
        return None, None
    return (
        f"no run since {last.isoformat(timespec='minutes')}, expected every "
        f"{schedule.every} {unit}"
    ), None

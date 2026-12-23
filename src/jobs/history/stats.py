"""Run-duration percentiles, health, and stuck-run detection for the Jobs tab.

Split out of :mod:`src.jobs` — run-history file storage lives
in :mod:`src.jobs.history.history`, schtasks sync + spawn helpers in
:mod:`src.jobs.schedule.schtasks`, and the mutex queue in :mod:`src.jobs.run.queue`.
"""

from __future__ import annotations

import math
import time
from datetime import datetime, timedelta
from threading import Lock
from typing import Any, Dict, List, Optional, Tuple

from src.jobs.history.history import latest_run, list_runs, parse_stamp
from src.jobs.registry.config import Job
from src.jobs.run.outcome import OUTCOME_DEFERRED, OUTCOME_UNCONFIRMED
from src.jobs.run.run_status import FINISHED, NOT_A_FIRE, RunStatus, run_status

# Process-local TTL cache. Reset per job by `invalidate_stats_cache` once a
# run finalises so the row updates promptly without waiting out the TTL.
_STATS_TTL_SECONDS = 30.0
_stats_cache: Dict[str, Tuple[float, Dict[str, Any]]] = {}
_stats_lock = Lock()


def cooldown_check(
    job: Job, *, now: Optional[datetime] = None
) -> Optional[Tuple[int, int, str]]:
    """Return cooldown state for ``job``, or ``None`` when allowed to run.

    Returns ``(remaining_seconds, cooldown_seconds, anchor_run_id)`` when
    ``job`` is inside its cooldown window. ``remaining_seconds`` is the
    ceiling — i.e. always ``>= 1`` when returned — suitable for a
    ``Retry-After`` header.

    The anchor is the most recent **non-skipped** run. Measuring against
    skipped records too would turn a fixed cooldown into a sliding
    debounce: every rejected mash-fire would push the next allowed fire
    further away. So skipped records are explicitly ignored when picking
    the anchor.

    Returns ``None`` when:
      * the job has no cooldown configured (``None`` or ``0``),
      * the job has never produced a non-skipped run,
      * the anchor's ``started_at`` is missing or unparseable, or
      * the most recent non-skipped run started long enough ago.
    """
    cooldown = job.cooldown_seconds
    if not cooldown:
        return None
    anchor: Optional[Dict[str, Any]] = None
    for run in list_runs(job.id):
        # skipped (cooldown no-ops) and dry-run records are
        # not real fires — counting them as the anchor would let a dry
        # verification reset the cooldown window.
        if run_status(run) in NOT_A_FIRE:
            continue
        anchor = run
        break
    if anchor is None:
        return None
    started = parse_stamp(anchor.get("started_at"))
    if started is None:
        return None
    reference = now or datetime.now()
    elapsed = (reference - started).total_seconds()
    remaining = cooldown - elapsed
    if remaining <= 0:
        return None
    return int(math.ceil(remaining)), cooldown, str(anchor.get("run_id") or "")


def _duration_for(record: Dict[str, Any]) -> Optional[float]:
    """Pick up persisted ``duration_seconds`` or derive from started/finished."""
    persisted = record.get("duration_seconds")
    if isinstance(persisted, (int, float)) and persisted >= 0:
        return float(persisted)
    started = parse_stamp(record.get("started_at"))
    finished = parse_stamp(record.get("finished_at"))
    if started and finished and finished >= started:
        return (finished - started).total_seconds()
    return None


def _percentile(values: List[float], pct: float) -> Optional[float]:
    """Plain nearest-rank percentile — no SciPy. ``pct`` is in [0, 1]."""
    if not values:
        return None
    s = sorted(values)
    if len(s) == 1:
        return s[0]
    idx = max(0, min(len(s) - 1, int(round(pct * (len(s) - 1)))))
    return s[idx]


def _compute_stats(
    job_id: str,
    *,
    now: Optional[datetime] = None,
    runs: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """Read-only computation of ``run_stats`` — see :func:`run_stats`."""
    if runs is None:
        runs = list_runs(job_id)  # newest first
    now = now or datetime.now()
    completed_durations: List[float] = []
    success_recent = 0
    failed_recent = 0
    unconfirmed_recent = 0
    cutoff = now - timedelta(days=30)
    for r in runs:
        status = r.get("status")
        outcome = r.get("outcome") or status
        started = parse_stamp(r.get("started_at"))
        if outcome == OUTCOME_DEFERRED:
            # A deferred run declined the work on purpose. It is
            # neither side of the success ratio, and its seconds-long
            # duration says nothing about how long the real work takes, so it
            # stays out of the p95 that sets the stuck and watchdog
            # thresholds.
            continue
        if run_status(r) in FINISHED:
            d = _duration_for(r)
            if d is not None:
                completed_durations.append(d)
            if started and started >= cutoff:
                # An unconfirmed run leaves the ratio entirely
                # rather than joining either side of it: counting it as a
                # failure is the false alarm this issue is about, and counting
                # it as a success is the worse half of the same mistake. It is
                # reported as its own number instead.
                if outcome == OUTCOME_UNCONFIRMED:
                    unconfirmed_recent += 1
                elif run_status(r) is RunStatus.SUCCESS:
                    success_recent += 1
                else:
                    failed_recent += 1
    # last7 oldest-left so the sparkline reads left→right chronologically.
    # Both keys ride: ``status`` for older consumers, ``outcome``
    # for the dot colour.
    last7 = [
        {
            "status": r.get("status"),
            "outcome": r.get("outcome") or r.get("status"),
            "run_id": r.get("run_id"),
        }
        for r in list(reversed(runs[:7]))
    ]
    p50 = _percentile(completed_durations, 0.5)
    p95 = _percentile(completed_durations, 0.95)
    total_recent = success_recent + failed_recent
    return {
        "p50": p50,
        "p95": p95,
        "success_rate_30d": (success_recent / total_recent) if total_recent else None,
        "unconfirmed_30d": unconfirmed_recent,
        "completed_count": len(completed_durations),
        "last7": last7,
    }


def run_stats(
    job_id: str,
    *,
    fresh: bool = False,
    runs: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """Return aggregated stats for ``job_id`` (process-local 30 s cache).

    Shape::

        {
          "p50": Optional[float],          # seconds, completed runs only
          "p95": Optional[float],
          "success_rate_30d": Optional[float],  # None when zero recent runs
          "unconfirmed_30d": int,          # runs whose delivery was never
                                           # established; excluded from the
                                           # ratio above
          "completed_count": int,
          "last7": [{"status": str, "outcome": str, "run_id": str}, ...]
        }

    ``success_rate_30d`` is a ratio over runs with a *known* outcome only. A
    job whose every recent run was unconfirmed reports ``None`` there and a
    non-zero ``unconfirmed_30d`` — "we cannot say", not "0%". A ``deferred``
    run is left out of the ratio, the durations and
    ``completed_count``. It still appears in ``last7``.

    ``fresh=True`` skips the cache — used by the stuck-run check, which
    pays the cost rarely (only when the latest run is still running).
    ``runs`` is the job's :func:`list_runs` when the caller just read it, used
    on a cache miss instead of reading the history again.
    """
    now = time.monotonic()
    if not fresh:
        with _stats_lock:
            hit = _stats_cache.get(job_id)
            if hit is not None and now - hit[0] < _STATS_TTL_SECONDS:
                return hit[1]
    stats = _compute_stats(job_id, runs=runs)
    with _stats_lock:
        _stats_cache[job_id] = (now, stats)
    return stats


def invalidate_stats_cache(job_id: Optional[str] = None) -> None:
    """Drop one job's cached stats (or all of them when ``job_id`` is None).

    Called after a run finalises so the row updates promptly without
    waiting out the 30 s TTL.
    """
    with _stats_lock:
        if job_id is None:
            _stats_cache.clear()
        else:
            _stats_cache.pop(job_id, None)
    # The polls' snapshot holds these stats too. The run's own
    # write_run_json marked it dirty a moment earlier, and a read in between
    # may have stored the old stats and consumed that mark, so mark it again.
    from src.jobs.history.snapshot import mark_dirty

    mark_dirty(job_id)


# How many *completed* runs a job needs before its derived duration
# threshold is trusted to auto-kill. The same threshold has
# always been safe to *warn* on with zero history — a false ⚠️ costs a
# glance — but killing a healthy run is not recoverable, so the executor's
# watchdog refuses to derive a ceiling until the history can carry it. A
# job with thinner history than this gets no derived ceiling at all
# (``None`` — "can't tell", never "300 s"); set ``max_runtime_seconds``
# explicitly to give it one.
WATCHDOG_MIN_COMPLETED_RUNS = 5

# A run looks stuck once it outlasts three times the job's own p95 (tail
# jitter alone rarely does), and never before the floor (a job with a tiny or
# missing p95 would otherwise flag within seconds).
STUCK_P95_FACTOR = 3.0
STUCK_FLOOR_SECONDS = 300.0


def _threshold_from_stats(
    stats: Dict[str, Any], p95_factor: float, floor_seconds: float
) -> float:
    """``max(p95 × factor, floor_seconds)`` off an already-computed stats dict."""
    p95 = stats.get("p95") or 0.0
    return max(p95 * p95_factor, floor_seconds)


def stuck_threshold_seconds(
    job_id: str,
    *,
    p95_factor: float = STUCK_P95_FACTOR,
    floor_seconds: float = STUCK_FLOOR_SECONDS,
) -> float:
    """Seconds a run may sit ``running`` before it looks stuck.

    The one place the "too long for *this* job" heuristic is defined.
    :func:`is_stuck` (the surface-only ⚠️ badge) and the executor's
    last-resort watchdog both read it, so the warning line
    and the auto-kill ceiling can never drift apart.
    """
    return _threshold_from_stats(
        run_stats(job_id, fresh=True), p95_factor, floor_seconds
    )


def derived_runtime_ceiling_seconds(
    job_id: str,
    *,
    p95_factor: float = STUCK_P95_FACTOR,
    floor_seconds: float = STUCK_FLOOR_SECONDS,
    min_completed: int = WATCHDOG_MIN_COMPLETED_RUNS,
) -> Optional[float]:
    """The watchdog's runtime ceiling for a job that sets none explicitly.

    Same threshold as :func:`stuck_threshold_seconds`, but ``None`` when
    the job has fewer than ``min_completed`` completed runs on record —
    a first-ever run, or a job whose history was just pruned, has no
    evidence for what "too long" means, and the floor would kill it at
    five minutes. Unknown is returned as unknown, not as a threshold.
    """
    stats = run_stats(job_id, fresh=True)
    if int(stats.get("completed_count") or 0) < min_completed:
        return None
    return _threshold_from_stats(stats, p95_factor, floor_seconds)


def is_stuck(
    job_id: str,
    *,
    latest: Optional[Dict[str, Any]] = None,
    p95_factor: float = STUCK_P95_FACTOR,
    floor_seconds: float = STUCK_FLOOR_SECONDS,
) -> bool:
    """``True`` when the latest run is ``running`` past a sane threshold.

    Threshold = :func:`stuck_threshold_seconds`. Surface-only — the UI
    shows ⚠️ and exposes a manual kill button. The *auto*-kill lives in
    the executor's watchdog, which derives its ceiling from
    the same helper but demands a minimum sample first.

    ``latest`` lets a caller that already holds the newest run record
    (e.g. one poll's worth of job decoration) pass it in and skip a
    redundant :func:`~src.jobs.history.history.latest_run` walk; omitted, it's
    fetched here exactly as before.
    """
    if latest is None:
        latest = latest_run(job_id)
    if run_status(latest) is not RunStatus.RUNNING:
        return False
    started = parse_stamp(latest.get("started_at"))
    if not started:
        return False
    threshold = stuck_threshold_seconds(
        job_id, p95_factor=p95_factor, floor_seconds=floor_seconds
    )
    elapsed = (datetime.now() - started).total_seconds()
    return elapsed > threshold


def consecutive_failed_runs(job_id: str) -> int:
    """Count the contiguous genuinely-failed runs at the top of the history.

    Stops at the first run that is not a failure — success, running, pending,
    unknown, or ``unconfirmed``. An unconfirmed run is not
    evidence of a failure, so it must not extend a failure streak; the whole
    point of the streak gate is to escalate a job that is provably broken, and
    a run of "we could not tell" is the opposite of proof. It breaks the streak
    rather than being skipped over: the runs on either side of it are not
    contiguous failures either.

    Used by the notification streak gate.
    """
    n = 0
    for r in list_runs(job_id):
        if (r.get("outcome") or r.get("status")) != "failed":
            break
        n += 1
    return n

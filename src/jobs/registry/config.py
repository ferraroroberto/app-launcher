"""Jobs registry — load, save, mutate ``config/jobs.json``.

The Jobs tab is the launcher's third surface (next to Coding and Apps).
A *job* is a one-shot script that any of three triggers can fire: a
phone tap (``POST /api/jobs/<id>/run``), a Stream Deck button (the same
HTTP call), or a schedule (Windows Task Scheduler). All three funnel
through the single executor :mod:`app.cli.commands.run_job_cmd`, so
every run produces a uniform run record under ``webapp/jobs/<id>/<rid>/``.

The file is one JSON document, gitignored, with a committed
``config/jobs.sample.json`` template:

    {
      "jobs": [
        {
          "id": "reporting-daily",
          "name": "Daily Reporting",
          "script_path": "<root>\\\\content-management\\\\launch_reporting.bat",
          "args": "auto",
          "schedule": {"type": "daily", "at": "06:00"},
          "added_at": "2026-05-23T..."
        }
      ]
    }

``script_path`` accepts either a ``.py`` Python script or a ``.bat``
Windows batch file. The executor dispatches on the suffix (see
``run_job_cmd``).

Schedule types are a bounded set — no raw cron expressions:

* ``none``           — manual only, no scheduled run
* ``minutes``        — every N minutes               (``every: int``)
* ``hourly``         — every N hours                 (``every: int``)
* ``daily``          — once a day at HH:MM           (``at: "HH:MM"``)
* ``daily_times``    — N times a day at HH:MM list   (``at: ["HH:MM",…]``)
* ``weekly``         — once a week                   (``day: "MON|…"``, ``at: "HH:MM"``)
* ``monthly``        — the month's first such weekday (``day: "MON|…"``, ``at: "HH:MM"``)
* ``once``           — a single one-off run          (``at: "YYYY-MM-DDTHH:MM"``)

This module owns registry *storage* (load/save the JSON file) and CRUD
(add/update/pause/resume/remove). The ``Schedule``/``Param``/``Job``/
``JobsConfig`` dataclasses and their ``*_from_dict``/``validate_*``
helpers live in :mod:`src.jobs.registry.config_models`; the chain-cycle graph
algorithm lives in :mod:`src.jobs.registry.config_chain`. Both are re-exported
here so existing callers (``from src.jobs.registry.config import X``) keep
working unchanged — same facade pattern as the earlier ``src.jobs``
split.

``DEFAULT_JOBS_PATH``/``load_jobs``/``save_jobs`` stay defined in *this*
module rather than moving to a storage-only submodule: tests across the
suite monkeypatch ``src.jobs.registry.config.DEFAULT_JOBS_PATH`` (and, in one
case, ``src.jobs.registry.config.load_jobs`` itself) directly, and a monkeypatch
only takes effect on the module that owns the name being patched — see
``src/jobs/__init__.py``'s docstring for the same gotcha on the ``src.jobs``
split.
"""

from __future__ import annotations

import json
import logging
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, List, Optional, Set, Tuple

from src import runtime_files
from src._json_io import atomic_write_json, file_lock, read_text_held
from src.jobs.registry.config_chain import (
    _validate_chain_consistency,
    detect_chain_cycle,
)
from src.jobs.registry.config_models import (
    MAX_COOLDOWN_SECONDS,
    MAX_MUTEX_GROUP_LEN,
    MAX_WATCHDOG_SECONDS,
    PARAM_KINDS,
    SCHEDULE_TYPES,
    WEEKLY_DAYS,
    Job,
    JobsConfig,
    Param,
    Schedule,
    _validate_chain_list,
    _validate_cooldown,
    _validate_max_runtime,
    _validate_mutex_group,
    _validate_no_output,
    env_from_dict,
    exit_outcomes_from_dict,
    job_from_dict,
    kind_config_from_dict,
    param_from_dict,
    params_from_dict,
    schedule_from_dict,
    validate_kind_shape,
    validate_principal_shape,
    validate_rerun_safe,
    validate_rerun_safe_shape,
)
from src.jobs.registry.naming import find_entry_name_clash, make_job_id
from src.jobs.run.webhook import webhook_from_dict

__all__ = [
    # models (src.jobs.registry.config_models)
    "SCHEDULE_TYPES",
    "WEEKLY_DAYS",
    "PARAM_KINDS",
    "MAX_COOLDOWN_SECONDS",
    "MAX_MUTEX_GROUP_LEN",
    "MAX_WATCHDOG_SECONDS",
    "Schedule",
    "schedule_from_dict",
    "Param",
    "param_from_dict",
    "params_from_dict",
    "Job",
    "env_from_dict",
    "exit_outcomes_from_dict",
    "job_from_dict",
    "make_job_id",
    "find_entry_name_clash",
    "kind_config_from_dict",
    "validate_kind_shape",
    "validate_principal_shape",
    "validate_rerun_safe",
    "validate_rerun_safe_shape",
    "JobsConfig",
    # chain (src.jobs.registry.config_chain)
    "detect_chain_cycle",
    # storage + CRUD (this module)
    "PROJECT_ROOT",
    "DEFAULT_JOBS_PATH",
    "load_jobs",
    "save_jobs",
    "exit_outcomes_for",
    "job_for",
    "jobs_file_lock",
    "get_by_id",
    "add_job",
    "update_job",
    "pause_job",
    "resume_job",
    "remove_by_id",
]

logger = logging.getLogger(__name__)

PROJECT_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_JOBS_PATH = PROJECT_ROOT / "config" / "jobs.json"


# ------------------------------------------------------------ load / save


def load_jobs(path: Optional[Path] = None) -> JobsConfig:
    """Read ``config/jobs.json`` into a :class:`JobsConfig`.

    Missing file → empty config. Malformed file → empty config + warning
    (the launcher must keep booting). Individual malformed rows are
    skipped with a warning; the rest of the file is kept.
    """
    target = Path(path) if path is not None else DEFAULT_JOBS_PATH
    if not target.exists():
        return JobsConfig()

    try:
        raw = json.loads(read_text_held(target))
    except (OSError, json.JSONDecodeError) as exc:
        logger.warning(f"⚠️  Could not read {target} ({exc}); starting fresh")
        return JobsConfig()

    jobs: List[Job] = []
    for row in raw.get("jobs") or []:
        if not isinstance(row, dict):
            continue
        try:
            jobs.append(job_from_dict(row))
        except ValueError as exc:
            _warn_malformed_row_once(f"{exc} ({row!r})")
    return JobsConfig(jobs=jobs)


# Every malformed row already warned about. The registry is re-read on every
# Board and Jobs poll, so one bad row logged once per poll: 181 lines per job
# in one e2e worker's log. A row that changes is a new message and
# warns again.
_warned_malformed_rows: Set[str] = set()


def _warn_malformed_row_once(detail: str) -> None:
    if detail in _warned_malformed_rows:
        return
    _warned_malformed_rows.add(detail)
    logger.warning(f"⚠️  Skipping malformed job row: {detail}")


def save_jobs(cfg: JobsConfig, path: Optional[Path] = None) -> Path:
    """Persist ``cfg`` to disk via an atomic ``.tmp`` swap."""
    target = Path(path) if path is not None else DEFAULT_JOBS_PATH
    runtime_files.make_dirs(target.parent)
    atomic_write_json(target, cfg.to_dict())
    return target


# (path, mtime_ns, size) -> {job_id: Job}. One entry: the registry is one
# file, and a changed stat means a fresh parse.
_registry_cache: Dict[Tuple[str, int, int], Dict[str, Job]] = {}


def job_for(job_id: str) -> Optional[Job]:
    """The registry row ``job_id``, or ``None`` for an unknown job or an
    unreadable registry.

    Every run-record read looks its job up here, which on the Jobs tab's 4 s
    poll is every retained run of every job. So the registry is parsed once
    per on-disk change (keyed on its stat), not once per record.
    """
    target = DEFAULT_JOBS_PATH
    try:
        stat = target.stat()
    except OSError:
        return None
    key = (str(target), stat.st_mtime_ns, stat.st_size)
    by_id = _registry_cache.get(key)
    if by_id is None:
        by_id = {job.id: job for job in load_jobs(target).jobs}
        _registry_cache.clear()
        _registry_cache[key] = by_id
    return by_id.get(job_id)


def exit_outcomes_for(job_id: str) -> Dict[int, str]:
    """``job_id``'s declared ``exit_outcomes``, ``{}`` if none.

    An unknown job, or an unreadable registry, declares nothing: its runs keep
    their persisted ``status``, which is the behaviour of a job with no deferred exit code.
    """
    job = job_for(job_id)
    return dict(job.exit_outcomes) if job else {}


@contextmanager
def jobs_file_lock() -> Iterator[None]:
    """Hold an exclusive interprocess lock for a registry read-modify-write.

    ``config/jobs.json`` has two genuinely separate-process writers — the
    webapp's ``PUT``/``POST /api/jobs/*`` routes and the spawned ``run-job``
    executor's own unlocked mutation in ``_cleanup_once_schedule`` — so an
    in-process lock alone can't prevent one writer's ``load_jobs()`` →
    mutate → ``save_jobs()`` from clobbering a concurrent writer's change
    with a stale ``os.replace``. Thin wrapper around the
    shared :func:`src._json_io.file_lock` (same pattern as
    ``src.jobs.run.queue._queue_file_lock`` / ``src.jobs.history.history._run_json_lock``)
    on a dedicated sidecar file. Exported so callers outside this module
    (``app.cli.commands.run_job_cmd._cleanup_once_schedule``) that bypass
    the mutators below and hand-roll their own load-mutate-save can still
    serialize against the same critical section.

    Resolves the lock path from :data:`DEFAULT_JOBS_PATH` on every call
    (rather than caching it) so tests that monkeypatch it redirect the
    lock file too, instead of touching the real production runs dir.
    """
    lock_path = DEFAULT_JOBS_PATH.parent / (DEFAULT_JOBS_PATH.name + ".lock")
    with file_lock(lock_path, label="jobs registry"):
        yield


# ----------------------------------------------------------- mutations


def get_by_id(cfg: JobsConfig, job_id: str) -> Optional[Job]:
    return next((j for j in cfg.jobs if j.id == job_id), None)


def _refuse_entry_name_clash(
    job_id: str, schedules: Tuple[Optional[Schedule], ...], jobs: List[Job]
) -> None:
    """``schtasks /Create /F`` overwrites a same-named entry without a word, so
    the registry never holds two jobs claiming one name.
    """
    clash = find_entry_name_clash(job_id, schedules, jobs)
    if clash is None:
        return
    name, other = clash
    raise ValueError(
        f"Task Scheduler entry name {name!r} clashes with job {other.name!r} "
        f"(id {other.id}); change the daily times or the schedule type"
    )


def add_job(cfg: JobsConfig, job: Job) -> Job:
    """Append ``job`` and persist. Raises ``ValueError`` on duplicate id,
    on a Task Scheduler entry-name clash, or on chain inconsistency (unknown downstream / cycle) — the cycle
    check sees the post-add registry, so adding the last edge of a cycle
    is rejected before the file is touched.

    Re-reads the registry from disk under :func:`jobs_file_lock` rather
    than trusting the caller's ``cfg`` snapshot — a snapshot
    taken before the lock can already be stale by the time this runs.
    ``cfg.jobs`` is refreshed in place on success so the caller's view
    stays current; left untouched on a rejected add, matching the old
    in-place-rollback behaviour.
    """
    if not job.added_at:
        job.added_at = datetime.now().isoformat(timespec="seconds")
    with jobs_file_lock():
        fresh = load_jobs()
        if any(j.id == job.id for j in fresh.jobs):
            raise ValueError(f"job id already exists: {job.id}")
        _refuse_entry_name_clash(job.id, (job.schedule, job.paused_schedule), fresh.jobs)
        fresh.jobs.append(job)
        try:
            _validate_chain_consistency(fresh)
        except ValueError:
            fresh.jobs.pop()
            raise
        fresh.jobs.sort(key=lambda j: j.name.lower())
        save_jobs(fresh)
    cfg.jobs = fresh.jobs
    return job


# Declarative spec for update_job's single-field edits: (attr name, transform
# applied to the raw incoming value, "only set when truthy" flag). Each entry
# drives one `setattr(job, attr, transform(fields[attr]))` in the loop below
# — a new plain field only needs a row here, not another hand-written branch.
# ``kind``/``script_path``/``kind_config`` (validated together as one
# effective post-edit shape) and ``on_success``/``on_failure`` (validated
# together with an atomic revert-on-cycle) don't fit this shape — both are
# genuinely cross-field and stay as their own explicit blocks below.
_SIMPLE_UPDATE_FIELDS: Tuple[Tuple[str, Callable[[Any], Any], bool], ...] = (
    ("name", lambda v: str(v).strip(), True),
    ("args", lambda v: str(v or ""), False),
    ("schedule", schedule_from_dict, False),
    ("params", params_from_dict, False),
    ("cooldown_seconds", _validate_cooldown, False),
    ("max_runtime_seconds", _validate_max_runtime, False),
    ("no_output_seconds", _validate_no_output, False),
    ("mutex_group", _validate_mutex_group, False),
    ("confirm", bool, False),
    ("rerun_safe", validate_rerun_safe, False),
    ("alert_on_failure", bool, False),
    ("visible", bool, False),
    ("elevated", bool, False),
    ("session_less", bool, False),
    ("webhook", webhook_from_dict, False),
    ("env", env_from_dict, False),
)


def _check_rerun_safe_edit(job: Job, fields: Dict[str, Any]) -> None:
    """Refuse an edit whose effective post-edit ``rerun_safe`` is not a bool or
    sits beside ``confirm`` / ``elevated``, before any field is mutated, so
    turning ``confirm`` on for a rerun-safe job fails like setting both at once.
    """
    if not {"rerun_safe", "confirm", "elevated"} & fields.keys():
        return
    validate_rerun_safe_shape(
        validate_rerun_safe(fields["rerun_safe"])
        if "rerun_safe" in fields
        else job.rerun_safe,
        bool(fields["confirm"]) if "confirm" in fields else job.confirm,
        bool(fields["elevated"]) if "elevated" in fields else job.elevated,
    )


def update_job(cfg: JobsConfig, job_id: str, **fields: Any) -> Optional[Job]:
    """In-place edit. Accepts every field named in ``_SIMPLE_UPDATE_FIELDS``
    above (the source of truth for plain single-field edits), plus the
    cross-field groups handled explicitly below: ``kind``/``script_path``/
    ``kind_config`` and ``on_success``/``on_failure``.

    Re-reads the registry from disk under :func:`jobs_file_lock` rather
    than trusting the caller's ``cfg`` snapshot — see
    :func:`add_job` for why. ``cfg.jobs`` is refreshed in place before
    every return, including an unknown-id ``None`` and a rejected edit,
    so the caller's view is always at least as current as the reload.
    """
    with jobs_file_lock():
        fresh = load_jobs()
        cfg.jobs = fresh.jobs
        job = get_by_id(fresh, job_id)
        if job is None:
            return None

        # visible/session_less are validated as the *effective* post-edit
        # pair — same discipline as the kind/script_path block
        # below, and checked before any mutation so a rejected edit leaves
        # the job untouched. An edit naming only one of the two is still
        # checked against the other's stored value.
        if "visible" in fields or "session_less" in fields:
            validate_principal_shape(
                bool(fields["visible"]) if "visible" in fields else job.visible,
                bool(fields["session_less"])
                if "session_less" in fields
                else job.session_less,
            )

        _check_rerun_safe_edit(job, fields)
        schedule = (
            schedule_from_dict(fields["schedule"]) if "schedule" in fields else job.schedule
        )
        _refuse_entry_name_clash(job.id, (schedule, job.paused_schedule), fresh.jobs)

        for attr, transform, only_if_truthy in _SIMPLE_UPDATE_FIELDS:
            if attr not in fields:
                continue
            raw = fields[attr]
            if only_if_truthy and not raw:
                continue
            setattr(job, attr, transform(raw))

        # kind / script_path / kind_config are validated together as the
        # *effective* post-edit shape — an edit to any one of
        # the three must still describe a structurally valid job, and
        # validation runs before any of the three is mutated so a rejected
        # edit leaves the job untouched.
        if "kind" in fields or "script_path" in fields or "kind_config" in fields:
            eff_kind = (
                str(fields["kind"] or "").strip() if "kind" in fields else job.kind
            )
            if "script_path" in fields:
                # Present-but-empty is meaningful here (clearing
                # script_path when switching to inline-shell/http-check),
                # not "no change".
                eff_script_path = str(fields["script_path"] or "").strip()
            else:
                eff_script_path = job.script_path
            eff_kind_config = (
                kind_config_from_dict(fields["kind_config"])
                if "kind_config" in fields
                else job.kind_config
            )
            validate_kind_shape(eff_kind, eff_script_path, eff_kind_config)
            if "kind" in fields:
                job.kind = eff_kind
            if "script_path" in fields:
                # Unlike other fields, an explicit empty string here is
                # meaningful (clearing script_path when switching to
                # inline-shell/http-check) rather than "no change" — so
                # this assigns whenever the key is present, not only when
                # truthy.
                job.script_path = eff_script_path
            if "kind_config" in fields:
                job.kind_config = eff_kind_config

        # Snapshot the chain edges so we can revert atomically on cycle.
        prev_success, prev_failure = job.on_success, job.on_failure
        if "on_success" in fields:
            job.on_success = _validate_chain_list("on_success", fields["on_success"])
        if "on_failure" in fields:
            job.on_failure = _validate_chain_list("on_failure", fields["on_failure"])
        if ("on_success" in fields) or ("on_failure" in fields):
            try:
                _validate_chain_consistency(fresh)
            except ValueError:
                job.on_success, job.on_failure = prev_success, prev_failure
                raise
        fresh.jobs.sort(key=lambda j: j.name.lower())
        save_jobs(fresh)
        cfg.jobs = fresh.jobs
    return job


def pause_job(cfg: JobsConfig, job_id: str) -> Optional[Job]:
    """Park the live schedule under ``paused_schedule`` and replace the
    active ``schedule`` with ``none`` so the schtasks resync layer
    removes the entries on the next sync. Idempotent — pausing an
    already-paused job is a no-op (the original payload is preserved).

    Re-reads the registry from disk under :func:`jobs_file_lock` rather
    than trusting the caller's ``cfg`` snapshot — see
    :func:`add_job` for why.
    """
    with jobs_file_lock():
        fresh = load_jobs()
        cfg.jobs = fresh.jobs
        job = get_by_id(fresh, job_id)
        if job is None:
            return None
        if job.is_paused:
            return job
        if job.schedule.type == "none":
            # Nothing to park — pausing a manual-only job would be a
            # confusing no-op, so reject explicitly so the UI can surface it.
            raise ValueError("cannot pause a job whose schedule is 'none'")
        job.paused_schedule = job.schedule
        job.schedule = Schedule(type="none")
        save_jobs(fresh)
    return job


def resume_job(cfg: JobsConfig, job_id: str) -> Optional[Job]:
    """Restore the parked ``paused_schedule`` onto ``schedule`` and clear
    the parked field. Resuming a job that was never paused is a no-op.

    Re-reads the registry from disk under :func:`jobs_file_lock` rather
    than trusting the caller's ``cfg`` snapshot — see
    :func:`add_job` for why.
    """
    with jobs_file_lock():
        fresh = load_jobs()
        cfg.jobs = fresh.jobs
        job = get_by_id(fresh, job_id)
        if job is None:
            return None
        if not job.is_paused or job.paused_schedule is None:
            return job
        job.schedule = job.paused_schedule
        job.paused_schedule = None
        save_jobs(fresh)
    return job


def remove_by_id(cfg: JobsConfig, job_id: str) -> Optional[Job]:
    """Remove the job with ``job_id`` and strip any leftover chain
    references to it from every other job's ``on_success`` /
    ``on_failure``. Cascade-strip is preferred over reject-if-referenced
    because reject would force users into a multi-step delete dance.

    Re-reads the registry from disk under :func:`jobs_file_lock` rather
    than trusting the caller's ``cfg`` snapshot — see
    :func:`add_job` for why.
    """
    with jobs_file_lock():
        fresh = load_jobs()
        cfg.jobs = fresh.jobs
        removed: Optional[Job] = None
        for i, job in enumerate(fresh.jobs):
            if job.id == job_id:
                removed = fresh.jobs.pop(i)
                break
        if removed is None:
            return None
        for j in fresh.jobs:
            if job_id in (j.on_success or ()):
                j.on_success = [x for x in j.on_success if x != job_id]
            if job_id in (j.on_failure or ()):
                j.on_failure = [x for x in j.on_failure if x != job_id]
        save_jobs(fresh)
        cfg.jobs = fresh.jobs
    return removed

"""Cross-job mutex queue for the Jobs tab (the queue half of mutex groups).

When a job carries a ``mutex_group`` and another job in the same group is
``running`` or ``pending``, the fresh fire is queued rather than rejected.
The finalising executor pops the next entry on its way out and spawns it
detached. Queue file lives at :data:`JOBS_QUEUE_PATH` (one JSON document,
keyed by group → FIFO list of pending entries).

Split out of :mod:`src.jobs` — run-history file storage lives
in :mod:`src.jobs.history.history`, schtasks sync in
:mod:`src.jobs.schedule.schtasks`, the detached spawner in :mod:`src.jobs.run.spawn`, and
percentiles/health in :mod:`src.jobs.history.stats`.
"""

from __future__ import annotations

import json
import logging
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from threading import Lock
from typing import Any, Callable, Dict, Iterator, List, Optional

from src import runtime_files
from src._json_io import atomic_write_json, file_lock
from src.jobs.history.history import (
    JOBS_RUNS_DIR,
    latest_run,
    new_run_dir,
    new_run_id,
    read_run,
    runs_dir,
    write_run_json,
)
from src.jobs.registry.argv import ArgvRejected
from src.jobs.registry.config import Job, get_by_id, load_jobs
from src.jobs.run.pre_start import FIELD as PRE_START_FIELD
from src.jobs.run.pre_start import alert, classify
from src.jobs.run.release import release_run
from src.jobs.run.run_status import RunStatus, is_active, run_status
from src.jobs.run.spawn import spawn_run_job_detached
from src.jobs.run.trigger import chain_trigger

logger = logging.getLogger(__name__)

JOBS_QUEUE_PATH = JOBS_RUNS_DIR / "_queue.json"
# In-process fast-path (cheap, avoids taking the file lock for same-process
# contention); the file lock below is what actually serializes the
# read-modify-write across processes.
_queue_lock = Lock()


@contextmanager
def _queue_file_lock() -> Iterator[None]:
    """Hold an exclusive interprocess lock for a queue-file read-modify-write.

    Enqueues can originate from genuinely separate OS processes — the
    webapp process and a spawned ``run-job`` executor process — so the
    in-process :data:`_queue_lock` alone doesn't prevent two writers from
    reading the same pre-write state and one clobbering the other's
    ``os.replace``. Thin wrapper around the shared
    :func:`src._json_io.file_lock` (same sidecar-lock pattern as
    ``src.jobs.history.history._run_json_lock``).

    Resolves the lock path from the current :data:`JOBS_QUEUE_PATH` value
    on every call (rather than caching it at import time) so tests that
    ``monkeypatch`` ``JOBS_QUEUE_PATH`` to a tmp dir redirect the lock file
    too, instead of touching the real production runs dir.
    """
    lock_path = JOBS_QUEUE_PATH.parent / (JOBS_QUEUE_PATH.name + ".lock")
    with file_lock(lock_path, label="mutex queue"):
        yield


def _read_queue_file() -> Dict[str, List[Dict[str, Any]]]:
    """Read the on-disk queue. Missing file → empty queue."""
    if not JOBS_QUEUE_PATH.is_file():
        return {}
    try:
        data = json.loads(JOBS_QUEUE_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        logger.warning(
            f"⚠️  mutex queue file unreadable ({exc}); treating as empty"
        )
        return {}
    if not isinstance(data, dict):
        return {}
    out: Dict[str, List[Dict[str, Any]]] = {}
    for group, entries in data.items():
        if not isinstance(group, str) or not isinstance(entries, list):
            continue
        out[group] = [e for e in entries if isinstance(e, dict)]
    return out


def _write_queue_file(state: Dict[str, List[Dict[str, Any]]]) -> None:
    """Persist the queue atomically. Drops groups whose list is empty."""
    runtime_files.make_dirs(JOBS_QUEUE_PATH.parent)
    pruned = {g: e for g, e in state.items() if e}
    atomic_write_json(JOBS_QUEUE_PATH, pruned)


def enqueue_mutex(group: str, entry: Dict[str, Any]) -> None:
    """Append ``entry`` to the FIFO under ``group``.

    Holds the in-process lock (fast-path for same-process races) nested
    inside the interprocess file lock (:func:`_queue_file_lock`), which is
    what actually serializes the read-modify-write across the webapp
    process and a spawned executor process.
    """
    with _queue_lock, _queue_file_lock():
        state = _read_queue_file()
        state.setdefault(group, []).append(entry)
        _write_queue_file(state)


def pop_mutex_entry(group: str) -> Optional[Dict[str, Any]]:
    """Atomically pop and return the head of ``group``'s queue, or
    ``None`` when the queue is empty / missing.
    """
    with _queue_lock, _queue_file_lock():
        state = _read_queue_file()
        entries = state.get(group) or []
        if not entries:
            return None
        head = entries[0]
        state[group] = entries[1:]
        _write_queue_file(state)
        return head


def peek_mutex_queue(group: str) -> List[Dict[str, Any]]:
    """Read-only snapshot of ``group``'s queue. Defensive copy."""
    with _queue_lock, _queue_file_lock():
        return list(_read_queue_file().get(group) or [])


def mutex_collision(jobs: List[Job], job: Job) -> Optional[Job]:
    """Return the *other* job in ``job.mutex_group`` that currently holds
    the group (latest run is ``running`` or ``pending``), or ``None``.

    Shared by the route's admission gate and the chain dispatcher so a
    chain-fired downstream gets the same queue-if-busy treatment as a
    manual fire.
    """
    if not job.mutex_group:
        return None
    # Local import avoids a src.jobs.run.queue <-> src.jobs.run.reap import cycle
    # (src.jobs.run.reap.reap_stranded_runs locally imports drain_mutex_queue from
    # here) — same pattern as write_run_json's local jobs_index import.
    # finalize_dead_runs (not reap_stranded_runs) deliberately skips the
    # mutex-queue drain: we're still mid-sweep deciding admission for
    # `job` itself, and draining here could spawn a queued sibling before
    # the rest of this same loop has re-checked it against that spawn.
    from src.jobs.run.reap import finalize_dead_runs

    for other in jobs:
        if other.id == job.id:
            continue
        if other.mutex_group != job.mutex_group:
            continue
        # A stranded "running" record (executor died before finalising)
        # must not wedge the group forever — reconcile it
        # before treating it as a live collision.
        finalize_dead_runs(other)
        latest = latest_run(other.id)
        if latest is None:
            continue
        if is_active(latest):
            return other
    return None


def seed_run_meta(
    job: Job,
    trigger: str,
    started_at: str,
    *,
    run_id: str,
    **extra: Any,
) -> Dict[str, Any]:
    """Build the common seed fields for a fresh ``run.json`` record.

    Every real fire path (manual / webhook / scheduled / chain / dry-run)
    writes the same seven fields — ``run_id`` / ``job_id`` / ``name`` /
    ``trigger`` / ``script_path`` / ``args`` / ``started_at`` — before
    layering on its own status/provenance fields. This is the one place
    that shape
    lives. ``run_id`` is required (the caller already created the run
    dir and knows its name); ``**extra`` merges on top, so a caller can
    pass e.g. ``status="running"`` or ``chained_from=upstream_id`` directly
    into the returned dict.
    """
    meta: Dict[str, Any] = dict(
        run_id=run_id,
        job_id=job.id,
        name=job.name,
        trigger=trigger,
        script_path=job.script_path,
        args=job.args,
        started_at=started_at,
    )
    meta.update(extra)
    return meta


def admit_and_spawn(
    jobs: List[Job],
    job: Job,
    trigger: str,
    *,
    params: Optional[Dict[str, Any]] = None,
    extra_meta: Optional[Dict[str, Any]] = None,
    on_run_dir: Optional[Callable[[Path], None]] = None,
    spawn_when_free: bool = True,
    spawn_error_key: str = "spawn_error",
    own_session: bool = False,
) -> Optional[Dict[str, Any]]:
    """Mutex admission for one fire: queue it behind a live sibling, or
    create the run and spawn it detached.

    The one implementation of the admission block that used to exist three
    times in parallel — the webapp route, the chain dispatcher, and the
    executor's own scheduled-fire gate. They had already
    drifted: ``dispatch_chain_run`` wrote ``status="failed"`` to disk but
    returned a meta dict still claiming ``"pending"``. A single status
    source means that class of drift cannot recur.

    Both branches pre-create the run dir, so the caller always gets a real
    ``run_id`` back:

    * **collision** — ``status="queued"`` plus ``mutex_group`` /
      ``mutex_blocked_by``, pushed onto the group's FIFO. The executor
      finalising the holder pops and spawns it (:func:`drain_mutex_queue`).
    * **free** — ``status="pending"``, then :func:`spawn_run_job_detached`.
      An ``OSError`` (the spawn itself failed) or a ``ValueError`` (the argv
      was refused before the spawn — see
      :func:`src.jobs.registry.argv.reject_cmd_unsafe`) is recorded on the run as
      ``status="failed"`` / ``exit_code=-1`` plus the reason under
      ``spawn_error_key``, so the UI surfaces the failure instead of a stuck
      ``pending``. Both are "this fire produced no child": the run dir is
      already on disk by then, so letting either escape would leave exactly
      the orphaned ``pending`` record this helper exists to prevent. The
      meta also carries ``refused``: ``True`` for the
      :class:`~src.jobs.registry.argv.ArgvRejected` case, ``False`` for a genuine
      ``OSError``, so an HTTP caller can answer 400 vs 500 instead of
      collapsing both into "the server broke".

    ``spawn_when_free=False`` is the executor's case: it is *already* the
    process that will run this job inline, so it only wants the queue half.
    With no collision it returns ``None`` having touched nothing — no run
    dir, no record — and the caller proceeds to run normally.

    ``own_session=True`` is the chain dispatcher's case: the free branch
    starts the run in the Job's own Windows session
    (:mod:`src.jobs.run.release`). A manual or webhook fire stays in the session
    it was asked from.

    Deliberately *not* absorbed here, because they genuinely differ per
    call site: cooldown admission (route-only — a chain or scheduled fire
    is an explicit consequence, not user mashing), the executor's "has this
    already been through a gate?" scoping, and the route's HTTP error
    translation.

    Returns the ``run.json`` metadata as written (``status`` one of
    ``queued`` / ``pending`` / ``failed``), or ``None`` in the
    ``spawn_when_free=False``-with-no-collision case.
    """
    holder = mutex_collision(jobs, job)
    if holder is None and not spawn_when_free:
        return None

    run_dir = new_run_dir(job.id, new_run_id())
    if on_run_dir is not None:
        on_run_dir(run_dir)
    meta = seed_run_meta(
        job,
        trigger,
        datetime.now().isoformat(timespec="seconds"),
        run_id=run_dir.name,
        **(extra_meta or {}),
    )
    if params:
        meta["params"] = params

    if holder is not None:
        return _queue_behind(job, holder, run_dir, meta, trigger, params)

    return _spawn_admitted(job, run_dir, meta, trigger, params, spawn_error_key, own_session)


def _spawn_admitted(
    job: Job, run_dir: Path, meta: Dict[str, Any], trigger: str,
    params: Optional[Dict[str, Any]], spawn_error_key: str, own_session: bool,
) -> Dict[str, Any]:
    """Record the run as ``pending`` and start it; a start with no child is ``failed``."""
    meta["status"] = RunStatus.PENDING
    write_run_json(run_dir, **meta)
    try:
        if own_session:
            release_run(job.id, run_dir.name, trigger, params or None, spawn_run_job_detached)
        else:
            spawn_run_job_detached(job.id, run_dir.name, trigger, params or None)
    except (OSError, ValueError) as exc:
        failed = _record_spawn_failure(job, run_dir, meta, trigger, exc, spawn_error_key)
        release_group(job)
        return failed

    logger.info(f"🚀 fired {job.id}/{run_dir.name} (trigger={trigger!r})")
    return meta


def _record_spawn_failure(
    job: Job, run_dir: Path, meta: Dict[str, Any], trigger: str, exc: Exception, spawn_error_key: str,
) -> Dict[str, Any]:
    """Record a spawn that produced no child as ``failed``, on disk and in ``meta``,
    alert, and fire the Job's ``on_failure`` chain. Releasing the group is the caller's."""
    # Reflect the failure in the *returned* meta too, not just on disk
    # — a caller reading the return value used to see a
    # stale status="pending" even though run.json already said "failed".
    failure: Dict[str, Any] = {
        "finished_at": datetime.now().isoformat(timespec="seconds"),
        "exit_code": -1,
        "status": RunStatus.FAILED,
        spawn_error_key: str(exc),
        "refused": isinstance(exc, ArgvRejected),
        PRE_START_FIELD: classify(job, exc),
    }
    meta.update(failure)
    write_run_json(run_dir, **failure)
    alert(job, run_dir)
    fire_chain(job, RunStatus.FAILED)
    logger.warning(
        f"⚠️  spawn failed {job.id}/{run_dir.name} "
        f"(trigger={trigger!r}): {exc}"
    )
    return meta


def _queue_behind(
    job: Job, holder: Job, run_dir: Path, meta: Dict[str, Any], trigger: str,
    params: Optional[Dict[str, Any]],
) -> Dict[str, Any]:
    """Record the run as ``queued`` behind ``holder`` and push it on the group's FIFO."""
    meta.update(
        status=RunStatus.QUEUED,
        mutex_group=job.mutex_group,
        mutex_blocked_by=holder.id,
    )
    write_run_json(run_dir, **meta)
    enqueue_mutex(
        job.mutex_group,
        {
            "job_id": job.id,
            "run_id": run_dir.name,
            "trigger": trigger,
            "params": params or None,
        },
    )
    logger.info(
        f"🪢 queued {job.id}/{run_dir.name} behind {holder.id} "
        f"(mutex_group={job.mutex_group!r}, trigger={trigger!r})"
    )
    return meta


def dispatch_chain_run(
    jobs: List[Job], downstream: Job, upstream_id: str
) -> Dict[str, Any]:
    """Fire ``downstream`` as a chain consequence of ``upstream_id``.

    Thin wrapper over :func:`admit_and_spawn` — the same mutex admission
    the route's ``POST /api/jobs/<id>/run`` uses — recording the upstream
    run on the record via ``chained_from``. Returns the metadata that
    ended up in ``run.json`` so the caller can log or surface it.

    Cooldown is intentionally NOT checked — chain fires are an explicit
    downstream consequence, not a user click. (The executor only
    cooldown-skips ``scheduled`` triggers, mirroring this policy from
    the other side: a chain trigger ``chain:<id>`` reaches the executor
    and runs straight through.)
    """
    meta = admit_and_spawn(
        jobs,
        downstream,
        chain_trigger(upstream_id),
        extra_meta={"chained_from": upstream_id},
        spawn_error_key="chain_spawn_error",
        own_session=True,
    )
    if meta is None:
        # Unreachable: ``None`` is the ``spawn_when_free=False`` case alone,
        # and a chain fire always spawns when the group is free. Raise
        # rather than fabricate a record — a chain hop with no run behind it
        # is a bug, not an empty result.
        raise RuntimeError(
            f"admit_and_spawn produced no run record for chain fire "
            f"{downstream.id} (upstream={upstream_id})"
        )
    return meta


def fire_chain(job: Job, status: str) -> None:
    """Fire the Jobs chained to ``job``'s outcome (``on_success`` / ``on_failure``).

    Called once per failed run, started or not: the once-per-streak rule of
    :mod:`src.jobs.run.pre_start` is for alerts only. Runs before the group is
    released, so a downstream in the same group goes ahead of its queue. Reads
    the registry afresh so an edit made during the run applies. Never raises.
    """
    downstream_ids: List[str] = []
    if status == RunStatus.SUCCESS:
        downstream_ids = list(job.on_success or [])
    elif status == RunStatus.FAILED:
        downstream_ids = list(job.on_failure or [])
    if not downstream_ids:
        return
    try:
        cfg = load_jobs()
        for did in downstream_ids:
            downstream = get_by_id(cfg, did)
            if downstream is None:
                logger.warning(f"⚠️  chain: unknown downstream {did!r} from {job.id} (skipping)")
                continue
            try:
                dispatch_chain_run(cfg.jobs, downstream, job.id)
            except Exception as exc:  # noqa: BLE001 — the other downstreams still fire
                logger.warning(f"⚠️  chain: dispatch {did!r} failed: {exc}")
    except Exception as exc:  # noqa: BLE001 — chain must not block finalise
        logger.warning(f"⚠️  chain: outer dispatch raised: {exc}")


def release_group(job: Job) -> None:
    """Start the next run waiting in ``job``'s mutex group. Never raises.

    Called once the run's terminal status is on disk, so a concurrent
    :func:`mutex_collision` sees this job as done.
    """
    if not job.mutex_group:
        return
    try:
        drain_mutex_queue(job.mutex_group)
    except Exception as exc:  # noqa: BLE001 — never block finalisation
        logger.warning(f"⚠️  mutex drain {job.mutex_group!r} raised: {exc}")


def settle_failed_start(job: Job) -> None:
    """What follows a pre-start failure already on disk, as after any failed run."""
    fire_chain(job, RunStatus.FAILED)
    release_group(job)


def drain_mutex_queue(
    group: str,
    *,
    spawn: Optional[
        Callable[[str, str, str, Optional[Dict[str, Any]]], int]
    ] = None,
) -> Optional[Dict[str, Any]]:
    """Start the next queued run of ``group`` in its own Job's session
    (:mod:`src.jobs.run.release`).

    Called wherever a run of the group ends (the finalising executor, the kill
    endpoint, the reaper, a failed start), so the group never wedges with an
    entry still queued. Returns the entry that was started, or ``None``.

    Nothing starts while another run holds the group: that run's own end
    drains it. An entry that cannot be started is failed, fires its Job's
    ``on_failure`` chain, and the next one is tried.
    """
    # Local import: same src.jobs.run.queue <-> src.jobs.run.reap cycle as mutex_collision.
    from src.jobs.run.reap import group_holder

    while peek_mutex_queue(group):
        holder = group_holder(load_jobs().jobs, group)
        if holder is not None:
            logger.info(f"🪢 mutex queue {group!r}: still held by {holder}, nothing released")
            return None
        entry = pop_mutex_entry(group)
        if entry is None:
            return None
        started = _start_queued(group, entry, spawn or spawn_run_job_detached)
        if started is not None:
            return entry if started else None
    return None


def _start_queued(
    group: str, entry: Dict[str, Any], spawn: Callable[[str, str, str, Optional[Dict[str, Any]]], int],
) -> Optional[bool]:
    """Start one popped entry: ``True`` started, ``False`` not startable as a
    queued run (malformed, or no longer ``queued``), ``None`` its start failed.

    The ``queued`` check is the double-spawn guard: a run in any other state
    was already taken by a concurrent finaliser.
    """
    job_id = entry.get("job_id")
    run_id = entry.get("run_id")
    if not isinstance(job_id, str) or not isinstance(run_id, str):
        logger.warning(
            f"⚠️  mutex queue {group!r}: dropping malformed entry {entry!r}"
        )
        return False
    run_dir = runs_dir(job_id) / run_id
    record = read_run(run_dir)
    if run_status(record) is not RunStatus.QUEUED:
        logger.warning(
            f"⚠️  mutex queue {group!r}: head {job_id}/{run_id} status "
            f"{record.get('status')!r} (expected 'queued'); skipping spawn"
        )
        return False
    trigger = str(entry.get("trigger") or "manual")
    params = entry.get("params") if isinstance(entry.get("params"), dict) else None
    write_run_json(run_dir, released_at=datetime.now().isoformat(timespec="seconds"))
    try:
        release_run(job_id, run_id, trigger, params, spawn)
    except (OSError, ValueError) as exc:
        # ValueError as well as OSError, for the same reason `admit_and_spawn`
        # catches both: a refused argv (src.jobs.registry.argv.reject_cmd_unsafe) is
        # "this fire produced no child", not a bug to unwind through. The
        # queued branch enqueues without attempting a spawn, so the refusal
        # lands here, where no caller is the fire's own.
        logger.error(
            f"❌ mutex queue {group!r}: spawn failed for {job_id}/{run_id}: {exc}"
        )
        # Don't re-enqueue: the operator can re-fire manually, and refusing to
        # retry blindly keeps a misconfigured job from spinning forever. The
        # record is failed here because nothing else ever moves a popped
        # ``queued`` run on.
        job = get_by_id(load_jobs(), job_id)
        if job is None:
            logger.warning(f"⚠️  mutex queue {group!r}: {job_id} is no longer registered, no alert")
            write_run_json(run_dir, status=RunStatus.FAILED, exit_code=-1, spawn_error=str(exc))
        else:
            _record_spawn_failure(job, run_dir, {}, trigger, exc, "spawn_error")
        return None
    logger.info(
        f"🪢 mutex queue {group!r}: spawned next run {job_id}/{run_id} "
        f"(trigger={trigger})"
    )
    return True

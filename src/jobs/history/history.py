"""Run-history file storage for the Jobs tab.

Every run (manual or scheduled) creates ``webapp/jobs/<job_id>/<run_id>/``
with ``run.json`` (metadata) and ``output.log`` (combined stdout+stderr).
Mirrors the audit pattern in :mod:`src.audit`. Pruned to
:data:`MAX_RUNS_PER_JOB` per job.

Split out of :mod:`src.jobs` — the schtasks sync layer lives in
:mod:`src.jobs.schedule.schtasks`, the mutex queue in :mod:`src.jobs.run.queue`, and
percentiles/health in :mod:`src.jobs.history.stats`; all three read run history
through this module.
"""

from __future__ import annotations

import json
import logging
import shutil
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, List, Optional

from src import runtime_files
from src._json_io import atomic_write_json, file_lock, read_text_held
from src.jobs.registry.config import exit_outcomes_for
from src.jobs.run.adapter_job import adapter_run_for
from src.jobs.run.outcome import run_outcome
from src.jobs.run.run_status import RunStatus, run_status

logger = logging.getLogger(__name__)

PROJECT_ROOT = Path(__file__).resolve().parents[3]

JOBS_RUNS_DIR = PROJECT_ROOT / "webapp" / "jobs"
MAX_RUNS_PER_JOB = 20


def parse_stamp(value: Any) -> Optional[datetime]:
    """A run record's or job's ISO stamp as a datetime, or ``None`` when absent or unreadable.

    The stamps are written by ``datetime.now().isoformat()``, so they are naive
    local time and compare against ``datetime.now()``; the value is returned as
    parsed, with no zone applied.
    """
    if not isinstance(value, str) or not value:
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None


def fired_at(record: Dict[str, Any]) -> Optional[datetime]:
    """When the fire that created this run record happened, or ``None`` without a record.

    The run dir is created at the fire, so its id carries the fire's time;
    ``started_at`` is restamped when a queued or handed-off run stops waiting,
    and stands in only for an id that is not a stamp.
    """
    started = parse_stamp(record.get("started_at"))
    if started is None:
        return None
    try:
        # The first 15 characters: a same-second collision appends ``-2``.
        return datetime.strptime(str(record.get("run_id"))[:15], "%Y%m%dT%H%M%S")
    except ValueError:
        return started


def runs_dir(job_id: str) -> Path:
    """Where this job's run history lives."""
    return JOBS_RUNS_DIR / job_id


def new_run_id() -> str:
    """A sortable, filesystem-safe run id."""
    return datetime.now().strftime("%Y%m%dT%H%M%S")


def new_run_dir(job_id: str, run_id: Optional[str] = None) -> Path:
    """Create and return ``webapp/jobs/<job_id>/<run_id>/``.

    Collisions are resolved by appending ``-2``, ``-3``, … to ``run_id``
    so two manual triggers within the same second never overwrite each
    other.
    """
    base = runs_dir(job_id)
    runtime_files.make_dirs(base)
    rid = run_id or new_run_id()
    target = base / rid
    n = 2
    while target.exists():
        target = base / f"{rid}-{n}"
        n += 1
    runtime_files.make_dirs(target, parents=False, exist_ok=False)
    runtime_files.make_dirs(target / "artifacts", parents=False, exist_ok=False)
    return target


# Terminal-outcome fields a Kill claims once it has fired. The webapp's
# Kill endpoint and the executor's natural finalise are separate processes
# writing the same ``run.json``; once a run is marked ``killed``, a later
# finalise must not silently downgrade these back to a "success" the user
# explicitly stopped. Resource stats (peak_rss_bytes, cpu_seconds) are not
# in this set — recording them post-kill is harmless.
_KILL_OWNED_FIELDS = ("status", "exit_code", "finished_at", "duration_seconds")


@contextmanager
def _run_json_lock(run_dir: Path) -> Iterator[None]:
    """Hold an exclusive interprocess lock for a ``run.json`` read-merge-swap.

    The two writers (the executor's finalise and the webapp's Kill endpoint)
    live in different processes, so a thread lock is not enough. Thin wrapper
    around the shared :func:`src._json_io.file_lock` (same
    ``msvcrt.locking``-on-a-sidecar pattern as ``src.jobs.run.queue._queue_file_lock``)
    on a dedicated ``run.json.lock`` file (never on ``run.json`` itself, which
    ``os.replace`` swaps out from under any held handle).
    """
    lock_path = run_dir / "run.json.lock"
    with file_lock(lock_path, label=f"run.json for {run_dir}"):
        yield


def write_run_json(run_dir: Path, **fields: Any) -> None:
    """Interprocess-locked atomic merge into ``run_dir / run.json``.

    The read-merge-swap is serialized across processes with an exclusive file
    lock so the executor's finalise and the webapp's Kill endpoint can't race
    on the same record. Kill precedence: once a Kill has marked the run
    ``killed=True``, a later natural finalise is not allowed to overwrite the
    terminal outcome (:data:`_KILL_OWNED_FIELDS`) back to success.
    """
    _merge_run_json(run_dir, fields, only_if=None)


def write_run_json_if(
    run_dir: Path,
    only_if: Callable[[Dict[str, Any]], bool],
    **fields: Any,
) -> bool:
    """:func:`write_run_json`, applied only when ``only_if`` accepts the record
    as it stands *under the run lock*.

    A caller that decided from an earlier read (the stranded-run reaper) can
    otherwise overwrite what another process wrote in the gap. Returns whether
    the merge happened; a missing or unreadable record is passed to ``only_if``
    as ``{}``.
    """
    return _merge_run_json(run_dir, fields, only_if=only_if)


def _merge_run_json(
    run_dir: Path,
    fields: Dict[str, Any],
    *,
    only_if: Optional[Callable[[Dict[str, Any]], bool]],
) -> bool:
    target = run_dir / "run.json"
    incoming = {k: v for k, v in fields.items() if v is not None}
    with _run_json_lock(run_dir):
        existing: Dict[str, Any] = {}
        if target.exists():
            try:
                existing = json.loads(read_text_held(target))
            except (OSError, json.JSONDecodeError):
                existing = {}
        if only_if is not None and not only_if(existing):
            return False
        # A write that is not itself (re)asserting the kill must not clobber a
        # kill already on record.
        if existing.get("killed") and not incoming.get("killed"):
            for key in _KILL_OWNED_FIELDS:
                incoming.pop(key, None)
        existing.update(incoming)
        atomic_write_json(target, existing)
    # The index is derived and deliberately updated after the canonical file
    # swap. A local import avoids a jobs_history <-> jobs_index import cycle.
    try:
        from src.jobs.history.index import sync_run

        sync_run(run_dir, existing)
    except Exception as exc:  # noqa: BLE001 — derived mirror never blocks canonical I/O
        logger.warning("⚠️ Jobs index sync failed for %s: %s", run_dir, exc)
    # The polls' in-memory snapshot recomputes this job on its next
    # read rather than waiting for a tick. Same local-import reason as above.
    from src.jobs.history.snapshot import mark_dirty

    mark_dirty(run_dir.parent.name)
    return True


# Header names safe to persist verbatim alongside a webhook run — never the
# secret or the raw signature value itself (only whether a signature header
# was present at all).
_WEBHOOK_SAFE_HEADERS = (
    "content-type",
    "x-github-event",
    "x-github-delivery",
)


def write_webhook_payload(
    run_dir: Path,
    *,
    provider: str,
    event: Optional[str],
    headers: Dict[str, str],
    payload: Any,
) -> None:
    """Persist the triggering webhook's payload to ``run_dir / _webhook.json``
    — so the run record is reproducible, mirroring ``run.json`` /
    ``output.log``. Written before the child spawns (the executor never
    touches this file), so it's present even for a run that lands in the
    mutex queue.
    """
    safe_headers = {
        name: headers[name] for name in _WEBHOOK_SAFE_HEADERS if name in headers
    }
    atomic_write_json(
        run_dir / "_webhook.json",
        {
            "provider": provider,
            "event": event,
            "headers": safe_headers,
            "payload": payload,
        },
    )


def read_webhook_payload(run_dir: Path) -> Optional[Dict[str, Any]]:
    """Read ``_webhook.json`` from ``run_dir``. Missing/malformed → ``None``."""
    target = run_dir / "_webhook.json"
    if not target.is_file():
        return None
    try:
        return json.loads(read_text_held(target))
    except (OSError, json.JSONDecodeError):
        return None


def read_run(
    run_dir: Path,
    exit_outcomes: Optional[Dict[int, str]] = None,
    adapter_run: Optional[bool] = None,
) -> Dict[str, Any]:
    """Read ``run.json`` from ``run_dir``, decorated with its outcome.

    Missing/malformed file → empty dict.

    The two derived keys are added here, at the one place every
    reader of a run record passes through, so the Jobs list, the run history,
    the Board's job cards and the stats aggregates cannot disagree about what a
    run's exit code meant:

    * ``outcome`` — ``status`` widened with ``"unconfirmed"`` for the exit codes
      fleet-config's scheduled-run adapter uses to say "this may well have
      delivered, but nobody established that", and with ``"deferred"`` for
      an exit code the job itself declares a designed deferral. See
      :mod:`src.jobs.run.outcome`.
    * ``outcome_reason`` — the code's one-line meaning, or ``None`` for an exit
      code the adapter does not define.

    Derived on read rather than persisted on write: the records already on disk
    showing a false red re-render correctly with no migration, and ``status``
    on disk keeps its original meaning.

    ``exit_outcomes`` is the owning job's own exit-code declaration;
    omitted, it is looked up from the registry by the run dir's parent name
    (``webapp/jobs/<job_id>/<run_id>``), so every caller gets it for free.
    ``adapter_run`` is likewise looked up when omitted; :func:`list_runs` passes
    both so a job's whole history resolves its registry row once, not per run.
    """
    target = run_dir / "run.json"
    if not target.exists():
        return {}
    try:
        record = json.loads(read_text_held(target))
    except (OSError, json.JSONDecodeError):
        return {}
    if not isinstance(record, dict):
        return {}
    job_id = run_dir.parent.name
    if exit_outcomes is None:
        exit_outcomes = exit_outcomes_for(job_id)
    if adapter_run is None:
        adapter_run = adapter_run_for(job_id)
    outcome, reason = run_outcome(record, exit_outcomes, adapter_run=adapter_run)
    record["outcome"] = outcome
    record["outcome_reason"] = reason
    return record


def list_runs(job_id: str) -> List[Dict[str, Any]]:
    """Newest-first list of decorated run records for ``job_id``."""
    base = runs_dir(job_id)
    if not base.is_dir():
        return []
    exit_outcomes = exit_outcomes_for(job_id)
    adapter_run = adapter_run_for(job_id)
    runs: List[Dict[str, Any]] = []
    for child in sorted(base.iterdir(), reverse=True):
        if not child.is_dir():
            continue
        run = read_run(child, exit_outcomes, adapter_run)
        run.setdefault("run_id", child.name)
        runs.append(run)
    return runs


def latest_run(job_id: str) -> Optional[Dict[str, Any]]:
    runs = list_runs(job_id)
    return runs[0] if runs else None


def is_running(job_id: str) -> bool:
    """Cheap check — is the most recent run still in ``running`` state?"""
    latest = latest_run(job_id)
    return run_status(latest) is RunStatus.RUNNING


def prune_runs(job_id: str, keep: int = MAX_RUNS_PER_JOB) -> int:
    """Delete old runs beyond ``keep``.

    A record carrying ``pinned`` is outside the quota and is never deleted.
    Nothing sets the flag; records that already hold it keep their run.
    """
    base = runs_dir(job_id)
    if not base.is_dir():
        return 0
    children = [c for c in base.iterdir() if c.is_dir()]
    # Newest first by name — run ids are sortable timestamps.
    children.sort(key=lambda p: p.name, reverse=True)
    unpinned = [child for child in children if not read_run(child).get("pinned")]
    removed = 0
    for child in unpinned[keep:]:
        try:
            shutil.rmtree(child)
            removed += 1
            try:
                from src.jobs.history.index import remove_run

                remove_run(job_id, child.name)
            except Exception as exc:  # noqa: BLE001 — derived mirror is best-effort
                logger.warning("⚠️ Jobs index prune sync failed for %s: %s", child, exc)
        except OSError as exc:
            logger.debug(f"prune_runs: could not remove {child}: {exc}")
    return removed


def read_output_tail(run_dir: Path, max_bytes: int = 64 * 1024) -> str:
    """Read up to the last ``max_bytes`` of ``output.log``. Missing → ``""``."""
    target = run_dir / "output.log"
    if not target.is_file():
        return ""
    try:
        size = target.stat().st_size
        with target.open("rb") as fh:
            if size > max_bytes:
                fh.seek(size - max_bytes)
                # Drop a (possibly partial) first line after the seek.
                fh.readline()
            data = fh.read()
        return data.decode("utf-8", errors="replace")
    except OSError as exc:
        logger.debug(f"read_output_tail({target}) failed: {exc}")
        return ""


def list_artifacts(run_dir: Path) -> List[Dict[str, Any]]:
    """List immediate artifact files with stable download metadata."""
    base = run_dir / "artifacts"
    if not base.is_dir():
        return []
    artifacts: List[Dict[str, Any]] = []
    for path in sorted(base.iterdir(), key=lambda item: item.name.lower()):
        if not path.is_file():
            continue
        try:
            stat = path.stat()
        except OSError:
            continue
        artifacts.append(
            {
                "name": path.name,
                "size": stat.st_size,
                "mtime": datetime.fromtimestamp(stat.st_mtime).isoformat(
                    timespec="seconds"
                ),
            }
        )
    return artifacts

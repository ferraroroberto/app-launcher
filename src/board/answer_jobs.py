"""The answer sheet's sent answers, from the tap until their slow work lands.

Send on the Board's answer sheet stores each answer here and replies at once;
a background worker (:mod:`app.webapp.routers.board_owner`) then does the slow
part: the GitHub write of an owner check, or typing the message into the
chief. Each answer is one job, and the sheet shows one row per job.

A job's ``state`` is one of:

* ``received``: stored, its work not started yet;
* ``running``: its work is under way;
* ``done``: the write landed, or the chief's terminal confirmed the message;
* ``unconfirmed``: sent, but nothing confirmed it landed (the chief's terminal
  did not confirm the submit, or the launcher restarted mid-write); it is
  never retried, since it may well have landed. A chief send becomes ``done``
  only once the message is found in the chief's chat
  (:mod:`src.board.chief_receipt`), and one with no sign of it can be dismissed;
* ``failed``: the work did not happen; ``reason`` says why, and Retry runs it
  again.

Every job carries the ``key`` the page made for it. Accepting a key already on
file keeps the job on file, and a retry runs only a ``failed`` job, so a
resubmit or a Retry never posts a second comment or sends a second message.

Store: ``webapp/board-answer-jobs.json``, gitignored, atomically replaced: the
file, not memory, is the source, so the rows survive a reload, a second
device and a server restart. A finished job is kept for
:data:`KEEP_FINISHED_S` and the file for at most :data:`MAX_JOBS` jobs.
A missing or corrupt file reads as no jobs and never raises; a failed write
raises :class:`OSError` to the route.
"""

from __future__ import annotations

import logging
import re
import threading
import time
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

from src import runtime_files
from src._json_io import atomic_write_json, read_json_or

logger = logging.getLogger(__name__)

PROJECT_ROOT = Path(__file__).resolve().parents[2]

# Module-level so tests redirect it at a tmp_path (tests/conftest.py).
ANSWER_JOBS_FILE = PROJECT_ROOT / "webapp" / "board-answer-jobs.json"

RECEIVED = "received"
RUNNING = "running"
DONE = "done"
UNCONFIRMED = "unconfirmed"
FAILED = "failed"
STATES = (RECEIVED, RUNNING, DONE, UNCONFIRMED, FAILED)
FINISHED = (DONE, UNCONFIRMED, FAILED)

OWNER_CHECK = "owner_check"
CHIEF_SEND = "chief_send"
KINDS = (OWNER_CHECK, CHIEF_SEND)

# A day covers a failed row the owner comes back to; older rows are history.
KEEP_FINISHED_S = 24 * 3600
# One sheet sends at most 30 owner checks and one chief message; this keeps
# several sheets' rows while bounding the file.
MAX_JOBS = 200

# The page's own key: a UUID, or any short token of the same alphabet.
_KEY_RE = re.compile(r"^[A-Za-z0-9_-]{8,64}$")

# Two requests (a Done and a worker's state change) must not overwrite each other.
_lock = threading.Lock()


def valid_key(raw: Any) -> str:
    """``raw`` as a job key; ValueError when it is not one."""
    if not isinstance(raw, str) or not _KEY_RE.match(raw):
        raise ValueError("an answer key must be 8 to 64 letters, digits, - or _")
    return raw


def _clean(raw: Any) -> List[Dict[str, Any]]:
    if not isinstance(raw, dict) or not isinstance(raw.get("jobs"), list):
        return []
    jobs = []
    for job in raw["jobs"]:
        if (
            isinstance(job, dict) and isinstance(job.get("key"), str)
            and job.get("kind") in KINDS and job.get("state") in STATES
        ):
            jobs.append(job)
    return jobs


def _read(path: Path) -> List[Dict[str, Any]]:
    return _clean(read_json_or(path, {}, "Board answer jobs", expect=dict))


def _write(path: Path, jobs: List[Dict[str, Any]], now: float) -> None:
    kept = [
        j for j in jobs
        if j["state"] not in FINISHED or now - float(j.get("updated_at") or 0) < KEEP_FINISHED_S
    ][-MAX_JOBS:]
    runtime_files.make_dirs(path.parent)
    atomic_write_json(path, {"jobs": kept})


def _target(path: Optional[Path]) -> Path:
    return Path(path or ANSWER_JOBS_FILE)


def accept(new_jobs: Iterable[Dict[str, Any]], path: Optional[Path] = None,
           now: Optional[float] = None) -> List[Dict[str, Any]]:
    """Store each ``{key, kind, label, payload}`` as ``received``; return the jobs.

    A key already on file keeps the job on file (whatever its state), so a
    resubmitted answer is never run twice. The returned list is in the order
    given, each the job now on file.
    """
    moment = time.time() if now is None else now
    target = _target(path)
    with _lock:
        jobs = _read(target)
        by_key = {j["key"]: j for j in jobs}
        out = []
        for new in new_jobs:
            job = by_key.get(new["key"])
            if job is None:
                job = {
                    "key": new["key"], "kind": new["kind"], "label": new["label"],
                    "state": RECEIVED, "reason": "", "detail": "", "attempts": 0,
                    "created_at": moment, "updated_at": moment, "payload": new["payload"],
                }
                jobs.append(job)
                by_key[job["key"]] = job
            out.append(job)
        _write(target, jobs, moment)
    return [dict(j) for j in out]


def update(key: str, state: str, *, reason: str = "", detail: str = "",
           path: Optional[Path] = None, now: Optional[float] = None) -> Optional[Dict[str, Any]]:
    """Move job ``key`` to ``state``; the job, or ``None`` when it is not on file."""
    moment = time.time() if now is None else now
    target = _target(path)
    with _lock:
        jobs = _read(target)
        job = next((j for j in jobs if j["key"] == key), None)
        if job is None:
            return None
        job.update(state=state, reason=reason, detail=detail, updated_at=moment)
        _write(target, jobs, moment)
    return dict(job)


def claim(key: str, detail: str, path: Optional[Path] = None,
          now: Optional[float] = None) -> Optional[Dict[str, Any]]:
    """Move a ``received`` job to ``running`` and return it; ``None`` for any other.

    The one way a job starts, under the lock, so two tasks handed the same key
    (a resubmit while the first still waits) run it once.
    """
    moment = time.time() if now is None else now
    target = _target(path)
    with _lock:
        jobs = _read(target)
        job = next((j for j in jobs if j["key"] == key), None)
        if job is None or job["state"] != RECEIVED:
            return None
        job.update(state=RUNNING, reason="", detail=detail, updated_at=moment,
                   attempts=int(job.get("attempts") or 0) + 1)
        _write(target, jobs, moment)
    return dict(job)


def retry(key: str, path: Optional[Path] = None,
          now: Optional[float] = None) -> Optional[Dict[str, Any]]:
    """Put a ``failed`` job back to ``received``; any other job is returned as it is.

    ``None`` when ``key`` is not on file. Only a failed job runs again, so a
    Retry of one that landed (or may have) sends nothing.
    """
    moment = time.time() if now is None else now
    target = _target(path)
    with _lock:
        jobs = _read(target)
        job = next((j for j in jobs if j["key"] == key), None)
        if job is None:
            return None
        if job["state"] == FAILED:
            job.update(state=RECEIVED, reason="", detail="", updated_at=moment)
            _write(target, jobs, moment)
    return dict(job)


def note_sent(key: str, sent: Dict[str, Any], path: Optional[Path] = None) -> None:
    """Keep what job ``key`` is about to send and where to look for it."""
    target = _target(path)
    with _lock:
        jobs = _read(target)
        job = next((j for j in jobs if j["key"] == key), None)
        if job is None:
            return
        job["sent"] = sent
        _write(target, jobs, time.time())


def settle_unconfirmed(key: str, path: Optional[Path] = None, now: Optional[float] = None,
                       **changes: Any) -> None:
    """Apply ``changes`` to job ``key`` while it is still ``unconfirmed``.

    ``updated_at`` moves only with the state, so a check that finds nothing
    does not keep an old row from expiring.
    """
    moment = time.time() if now is None else now
    target = _target(path)
    with _lock:
        jobs = _read(target)
        job = next((j for j in jobs if j["key"] == key), None)
        if job is None or job["state"] != UNCONFIRMED:
            return
        if changes.get("state", UNCONFIRMED) != UNCONFIRMED:
            job.pop("dismissible", None)
            changes["updated_at"] = moment
        job.update(changes)
        _write(target, jobs, moment)


def dismiss(key: str, path: Optional[Path] = None,
            now: Optional[float] = None) -> Optional[Dict[str, Any]]:
    """Drop job ``key`` when its row offers a dismiss; the job as it was, else as it is.

    ``None`` when ``key`` is not on file. A job still on file after this call
    was not dismissible.
    """
    moment = time.time() if now is None else now
    target = _target(path)
    with _lock:
        jobs = _read(target)
        job = next((j for j in jobs if j["key"] == key), None)
        if job is None:
            return None
        if job["state"] == UNCONFIRMED and job.get("dismissible"):
            _write(target, [j for j in jobs if j["key"] != key], moment)
    return dict(job)


def chief_sends(path: Optional[Path] = None) -> List[Dict[str, Any]]:
    """Every chief send on file, with what it sent, oldest first."""
    return [dict(j) for j in _read(_target(path)) if j["kind"] == CHIEF_SEND]


def get(key: str, path: Optional[Path] = None) -> Optional[Dict[str, Any]]:
    """Job ``key`` as on file, or ``None``."""
    return next((dict(j) for j in _read(_target(path)) if j["key"] == key), None)


def recover(path: Optional[Path] = None, now: Optional[float] = None) -> List[str]:
    """After a restart: the keys still ``received``, to run again.

    A job left ``running`` was cut off mid-write by the restart and may have
    landed, so it becomes ``unconfirmed`` rather than run twice.
    """
    moment = time.time() if now is None else now
    target = _target(path)
    with _lock:
        jobs = _read(target)
        cut = [j for j in jobs if j["state"] == RUNNING]
        for job in cut:
            job.update(
                state=UNCONFIRMED, updated_at=moment,
                reason="the launcher restarted while this was being sent: check before answering again",
            )
        if cut:
            _write(target, jobs, moment)
            logger.warning("⚠️ answer jobs cut off by a restart, now unconfirmed: %s",
                           ", ".join(j["key"] for j in cut))
    return [j["key"] for j in jobs if j["state"] == RECEIVED]


def public(job: Dict[str, Any]) -> Dict[str, Any]:
    """A job as the page reads it: everything but what it sends."""
    return {k: v for k, v in job.items() if k not in ("payload", "sent")}


def snapshot(path: Optional[Path] = None) -> List[Dict[str, Any]]:
    """Every job on file, oldest first, as the page reads them."""
    return [public(j) for j in _read(_target(path))]

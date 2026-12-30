"""Shared atomic-JSON-write and interprocess-lock helpers.

The single place that owns the tempfile-then-``os.replace`` atomic-write
dance, so a call site under ``src/`` never hand-rolls its own suffix and
cleanup. Both the read and the swap wait out the moment another thread or
process has the file (:func:`_while_held`). It also owns the msvcrt-based
file-lock-with-retry pattern that both ``src.jobs.run.queue`` and
``src.jobs.history.history`` need for their own read-modify-write critical
sections.
"""

from __future__ import annotations

import json
import logging
import os
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable, Iterator, Optional, TypeVar

from src import runtime_files

try:  # Windows-only interprocess file lock (this repo runs Windows-only).
    import msvcrt
except ImportError:  # pragma: no cover - non-Windows fallback
    msvcrt = None  # type: ignore[assignment]

logger = logging.getLogger(__name__)

_T = TypeVar("_T")

# Windows refuses to replace a file any handle has open, and refuses a read that
# lands on the swap. Either lasts milliseconds, so a quarter second in all covers
# a loaded machine while a file that is refused for good still fails quickly.
_HELD_WAITS_S = (0.005, 0.01, 0.02, 0.04, 0.08, 0.1)


def _while_held(action: Callable[[], _T]) -> _T:
    """``action()``, repeated while the file is refused; the last refusal is raised.

    A lock in the owning module cannot do this: several stores are written by
    one process and read by another.
    """
    for wait in _HELD_WAITS_S:
        try:
            return action()
        except PermissionError:
            time.sleep(wait)
    return action()


def read_text_held(path: Path, *, encoding: str = "utf-8") -> str:
    """``path``'s text, repeating a refused read; the last refusal is raised.

    For a reader that must tell "missing" from "unreadable": it keeps its own
    error handling, which :func:`read_json_or` would fold into one default.
    """
    return _while_held(lambda: path.read_text(encoding=encoding))


def replace_held(src: Path, dst: Path) -> None:
    """:func:`src.runtime_files.replace`, repeated while a reader holds ``dst``.

    For a writer with a step between the write and the swap, which
    :func:`atomic_write_json` has no room for.
    """
    _while_held(lambda: runtime_files.replace(src, dst))


def read_json_or(
    path: Path,
    default: _T,
    label: str,
    *,
    expect: Optional[type] = None,
) -> Any:
    """Read the JSON document at ``path``, or ``default`` when it can't be had.

    The tolerant reader for runtime state a restart must survive: a missing
    file is the normal first-run case and returns ``default`` silently; a read
    refused because a write is swapping the file is repeated briefly; an
    unreadable or corrupt file logs a warning naming ``label`` (never the
    exception text, which can carry a path) and returns ``default``. With
    ``expect`` (``dict`` or ``list``) a document of any other shape also
    returns ``default``. A caller that must tell "nothing saved" from "could
    not read it" does not use this.
    """
    try:
        raw = json.loads(read_text_held(path))
    except FileNotFoundError:
        return default
    except (OSError, ValueError) as exc:
        logger.warning("⚠️ %s unreadable: %s", label, exc.__class__.__name__)
        return default
    if expect is not None and not isinstance(raw, expect):
        return default
    return raw


def atomic_write_json(target: Path, payload: Any, *, indent: int = 2) -> None:
    """Write ``payload`` as JSON to ``target`` atomically.

    Serializes to a sibling ``<name><suffix>.tmp`` file, then ``os.replace``s
    it over ``target`` — the swap is all-or-nothing, so a crash mid-write or
    a concurrent reader never observes a partially-written file. A swap refused
    because a reader has ``target`` open is repeated briefly. Caller is
    responsible for ensuring ``target.parent`` exists.

    A write that fails *after* the temp file lands — the ``os.replace`` is
    refused, the disk fills mid-write — must not leave that ``.tmp`` behind.
    The cleanup belongs here, where the temp-file name is known, rather than
    in each call site re-deriving it: the ``finally`` removes the temp file
    if it still exists, which after a successful ``os.replace`` it never
    does (the swap consumes it).

    A *serialization* failure leaks nothing either way — ``json.dumps`` runs
    before ``write_text`` opens the file — so the leak this closes is
    specifically the post-write one.
    """
    tmp = target.with_suffix(target.suffix + ".tmp")
    try:
        runtime_files.save_text(tmp, json.dumps(payload, indent=indent))
        _while_held(lambda: os.replace(tmp, target))
    finally:
        try:
            # security-exempt: the temp file beside a state file of the app, in the folder its owner configured
            tmp.unlink(missing_ok=True)
        except OSError:
            # Best effort: a stray temp file must never mask the real error.
            pass


@contextmanager
def file_lock(lock_path: Path, *, label: str) -> Iterator[None]:
    """Hold an exclusive interprocess lock for a read-modify-write section.

    Shared by :mod:`src.jobs.run.queue` (``_queue_file_lock``) and
    :mod:`src.jobs.history.history` (``_run_json_lock``) — both need to serialize a
    read-modify-``os.replace`` across genuinely separate OS processes (the
    webapp process and a spawned executor process). Uses a Windows
    ``msvcrt.locking`` byte-range lock on a dedicated ``lock_path`` sidecar
    file, never on the JSON document itself (which ``os.replace`` swaps out
    from under any held handle). Retries a few times before giving up and
    proceeding unlocked — logged via ``label`` — since losing serialization
    is far better than wedging the caller's operation forever.

    Callers resolve ``lock_path`` themselves (rather than this helper
    caching it) so tests that monkeypatch the underlying JSON path redirect
    the lock file too, instead of touching a stale production path.
    """
    # The caller's atomic write lands in this folder next, so it must exist
    # on the lock-less (non-Windows) path too, not only where a sidecar is opened.
    runtime_files.make_dirs(lock_path.parent)
    if msvcrt is None:  # pragma: no cover - non-Windows fallback
        yield
        return
    handle = runtime_files.open_for_write(lock_path, "a+b")
    locked = False
    try:
        for attempt in range(3):
            try:
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK, 1)
                locked = True
                break
            except OSError:
                if attempt == 2:
                    logger.warning(
                        "⚠️  %s lock contended — writing unlocked", label
                    )
        yield
    finally:
        if locked:
            try:
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            except OSError:
                pass
        handle.close()

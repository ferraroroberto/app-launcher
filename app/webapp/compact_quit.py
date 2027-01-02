"""Compact a session, wait for the compaction to finish, then quit it.

The wait runs here, not in the page: a phone that locks mid-compaction must not
leave the quit undone.

The finish is read from the session's transcript. A manual ``/compact`` fires no
``Stop`` hook, so the status the Board reads for a turn end never moves; Claude
Code appends a ``compact_boundary`` record when the compaction is done.

Every outcome but a seen boundary leaves the session running. State is held in
memory: a webapp restart drops the wait, which also leaves the session running.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from pathlib import Path
from typing import Any, Awaitable, Callable, Dict, Optional, Tuple

from app.webapp.route_pools import SESSION_FILES, run_on

logger = logging.getLogger(__name__)

COMPACTING = "compacting"
QUITTING = "quitting"
FAILED = "failed"

FINISHED = "finished"

# A compaction takes under a minute; the bound also covers a turn already
# running, which the command waits behind.
TIMEOUT_S = 600.0
POLL_S = 2.0
# How long a failure stays on the row, so a page that was asleep still says it.
FAILED_TTL_S = 600.0



class NotSubmitted(Exception):
    """``/compact`` reached the input box and no Enter followed."""


_entries: Dict[str, Dict[str, Any]] = {}
_tasks: Dict[str, "asyncio.Task[None]"] = {}


def status(sid: str) -> Optional[Dict[str, Any]]:
    """``{state, reason, at}`` for one session's row, else ``None``."""
    entry = _entries.get(sid)
    if entry and entry["state"] == FAILED and time.time() - entry["at"] > FAILED_TTL_S:
        del _entries[sid]
        return None
    return entry


def in_flight(sid: str) -> bool:
    entry = status(sid)
    return entry is not None and entry["state"] != FAILED


def _set(sid: str, state: str, reason: str = "") -> None:
    _entries[sid] = {"state": state, "reason": reason, "at": time.time()}


def compaction_outcome(line: bytes) -> Optional[Tuple[str, str]]:
    """``(FINISHED|FAILED, reason)`` when one transcript line settles the wait."""
    if b"ompact" not in line:
        return None
    try:
        obj = json.loads(line)
    except ValueError:
        return None
    if not isinstance(obj, dict) or obj.get("isSidechain") is True:
        return None
    if obj.get("type") == "system" and obj.get("subtype") == "compact_boundary":
        # An automatic compaction of a turn still running is not the one asked for.
        meta = obj.get("compactMetadata")
        if isinstance(meta, dict) and meta.get("trigger") == "manual":
            return FINISHED, ""
        return None
    message = obj.get("message")
    content = message.get("content") if isinstance(message, dict) else obj.get("content")
    if not isinstance(content, str):
        return None
    if content.startswith("<local-command-stderr>") and "ompact" in content:
        reason = content[len("<local-command-stderr>"):].split("</local-command-stderr>")[0]
        return FAILED, reason.strip()[:200]
    if content.startswith("<local-command-stdout>Not enough messages to compact"):
        return FAILED, "Not enough messages to compact."
    return None


def _read_new(path: Path, offset: int) -> Tuple[Optional[Tuple[str, str]], int]:
    """The outcome in the whole lines appended past ``offset``, and the new offset."""
    with path.open("rb") as fh:
        fh.seek(offset)
        data = fh.read()
    end = data.rfind(b"\n") + 1
    for line in data[:end].splitlines():
        outcome = compaction_outcome(line)
        if outcome:
            return outcome, offset + end
    return None, offset + end


async def _wait_then_quit(
    sid: str,
    transcript: Path,
    offset: int,
    alive: Callable[[], Awaitable[bool]],
    quit_session: Callable[[], Awaitable[Any]],
    timeout_s: float,
    poll_s: float,
) -> None:
    deadline = time.monotonic() + timeout_s
    try:
        while True:
            # Stopped by hand, or gone on its own: nothing left to quit or report.
            if not await alive():
                _entries.pop(sid, None)
                return
            try:
                outcome, offset = await run_on(SESSION_FILES, _read_new, transcript, offset)
            except OSError as exc:
                logger.warning("⚠️ compact and quit %s: transcript unreadable: %s", sid[:8], exc)
                outcome = None
            if outcome:
                break
            if time.monotonic() >= deadline:
                outcome = FAILED, f"no sign it finished within {int(timeout_s // 60)} minutes"
                break
            await asyncio.sleep(poll_s)
        verdict, reason = outcome
        if verdict == FAILED:
            logger.warning("⚠️ compact and quit %s: %s; left running", sid[:8], reason)
            _set(sid, FAILED, reason)
            return
        _set(sid, QUITTING)
        logger.info("ℹ️ compact and quit %s: compacted, quitting", sid[:8])
        await quit_session()
        _entries.pop(sid, None)
    except Exception as exc:  # noqa: BLE001 - a background task must report, not vanish
        logger.warning("⚠️ compact and quit %s failed; left as it is: %s", sid[:8], exc)
        _set(sid, FAILED, "compacted, but the stop failed"
             if _entries.get(sid, {}).get("state") == QUITTING else "the wait failed, see the log")
    finally:
        _tasks.pop(sid, None)


async def start(
    sid: str,
    transcript: Path,
    *,
    send_compact: Callable[[], Awaitable[Dict[str, Any]]],
    alive: Callable[[], Awaitable[bool]],
    quit_session: Callable[[], Awaitable[Any]],
    timeout_s: float = TIMEOUT_S,
    poll_s: float = POLL_S,
) -> "asyncio.Task[None]":
    """Send ``/compact`` and start the wait. A refused send raises and starts nothing.

    The caller checks :func:`in_flight` first, with no ``await`` in between.
    """
    _set(sid, COMPACTING)
    try:
        # Measured before the send, so no boundary can land ahead of the offset.
        offset = (await run_on(SESSION_FILES, transcript.stat)).st_size
        verdict = await send_compact()
        if verdict.get("submit_state") == "not_submitted":
            raise NotSubmitted()
    except BaseException:
        _entries.pop(sid, None)
        raise
    task = asyncio.create_task(
        _wait_then_quit(sid, transcript, offset, alive, quit_session, timeout_s, poll_s))
    _tasks[sid] = task
    return task

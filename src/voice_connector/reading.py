"""``read_output`` and ``wait_for_reply``: a session's assistant text, newer
than a cursor.

The cursor is opaque to the caller and carries the transcript route's
``log_id`` and a byte offset (``after=``). A cursor from a history that has
since been replaced (another ``log_id``, or the route's own ``reset``) answers
``reset: true`` with the newest reply. Only assistant text is returned: tool
calls, thinking and the owner's own prompts are left out.

For an agent whose history the transcript route cannot read, the text comes
from the Board's exchange route instead, marked ``incomplete``.
"""

from __future__ import annotations

import time
from typing import Any, Awaitable, Callable, Dict, List, Optional, Tuple

import anyio

from src.board import card_status
from src.voice_connector.answers import (
    SESSION_ENDED,
    SESSIONS_UNREADABLE,
    VoiceToolError,
    read,
)
from src.voice_connector.launcher import Fetch
from src.voice_connector.sessions import SESSIONS, Session, find, live_sessions

#: The most text one answer carries; past it ``truncated`` is set and the
#: cursor points at what was left out.
TEXT_CAP = 4000
#: The longest ``wait_for_reply`` blocks, well inside every vendor's tool
#: timeout (Claude's is reported as 300 s).
MAX_WAIT_S = 50.0
#: ``wait_for_reply`` polls the webapp no faster than this.
POLL_S = 1.0
#: Turns on the newest page: the last reply is in the last few.
_NEWEST_TURNS = 10
_CURSOR_PREFIX = "v1"

INCOMPLETE = "This session's history cannot be read directly, so this text may be incomplete."


def make_cursor(log_id: Any, offset: Any) -> Optional[str]:
    if not log_id or isinstance(offset, bool) or not isinstance(offset, int):
        return None
    return f"{_CURSOR_PREFIX}.{log_id}.{offset}"


def parse_cursor(cursor: str) -> Tuple[str, int]:
    parts = str(cursor or "").strip().split(".")
    if len(parts) != 3 or parts[0] != _CURSOR_PREFIX or not parts[1] or not parts[2].isdigit():
        raise VoiceToolError("That cursor is not one this connector gave; read again without one.")
    return parts[1], int(parts[2])


def _replies(entries: Any) -> List[Dict[str, Any]]:
    return [
        e for e in entries or []
        if isinstance(e, dict) and e.get("kind") == "assistant" and not e.get("sidechain")
        and str(e.get("text") or "").strip()
    ]


def _transcript(fetch: Fetch, s: Session, params: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """The transcript route's answer, or ``None`` when this session's history
    cannot be read there (the exchange route is asked instead)."""
    body = read(fetch, f"{SESSIONS}/{s.session_id}/transcript", params)
    if body.get("available"):
        return body
    reason = body.get("reason")
    if reason == "session_not_found":
        raise VoiceToolError(SESSION_ENDED)
    if reason == "session_host_unreachable":
        raise VoiceToolError(SESSIONS_UNREADABLE)
    return None


def _answer(s: Session, text: str, cursor: Optional[str], truncated: bool) -> Dict[str, Any]:
    answer: Dict[str, Any] = {
        "session": s.short, "name": s.name, "text": text, "truncated": truncated, "cursor": cursor,
    }
    if not text:
        answer["message"] = "Nothing new since the last read." if cursor else "It has not written a reply yet."
    return answer


def _fallback(fetch: Fetch, s: Session) -> Dict[str, Any]:
    body = read(fetch, f"/api/board/sessions/{s.session_id}/exchange")
    if not body.get("available"):
        reason = body.get("reason")
        if reason == "session_not_found":
            raise VoiceToolError(SESSION_ENDED)
        if reason == "session_host_unreachable":
            raise VoiceToolError(SESSIONS_UNREADABLE)
        answer = _answer(s, "", None, False)
        answer["message"] = "Nothing can be read from that session yet."
        return answer
    text = str(((body.get("assistant") or {}).get("text")) or "").strip()
    answer = _answer(s, text[-TEXT_CAP:], None, len(text) > TEXT_CAP)
    answer["incomplete"] = True
    answer["message"] = INCOMPLETE
    return answer


def _newest(fetch: Fetch, s: Session) -> Dict[str, Any]:
    page = _transcript(fetch, s, {"limit": _NEWEST_TURNS})
    if page is None:
        return _fallback(fetch, s)
    cursor = make_cursor(page.get("log_id"), page.get("size"))
    replies = _replies(page.get("entries"))
    if not replies:
        return _answer(s, "", cursor, False)
    last = replies[-1]
    text = str(last["text"]).strip()
    return _answer(s, text[:TEXT_CAP], cursor, len(text) > TEXT_CAP or bool(last.get("truncated")))


def _pack(replies: List[Dict[str, Any]], log_id: str, end: Any) -> Tuple[str, Optional[str], bool]:
    """The replies joined up to :data:`TEXT_CAP`, the cursor after what was
    taken, and whether anything was left for the next read."""
    parts: List[str] = []
    used = 0
    for index, entry in enumerate(replies):
        text = str(entry["text"]).strip()
        if used + len(text) <= TEXT_CAP:
            parts.append(text)
            used += len(text) + 2
            continue
        if parts:
            return "\n\n".join(parts), make_cursor(log_id, entry.get("offset")) or make_cursor(log_id, end), True
        # One reply alone is over the cap: its head, and the cursor after it.
        following = replies[index + 1].get("offset") if index + 1 < len(replies) else end
        return text[:TEXT_CAP], make_cursor(log_id, following) or make_cursor(log_id, end), True
    truncated = any(bool(e.get("truncated")) for e in replies)
    return "\n\n".join(parts), make_cursor(log_id, end), truncated


def _since(fetch: Fetch, s: Session, cursor: str) -> Dict[str, Any]:
    log_id, offset = parse_cursor(cursor)
    tail = _transcript(fetch, s, {"after": offset})
    if tail is None:
        return _fallback(fetch, s)
    if tail.get("reset") or tail.get("log_id") != log_id:
        answer = _newest(fetch, s)
        answer["reset"] = True
        return answer
    replies = _replies(list(tail.get("entries") or []) + list(tail.get("pending") or []))
    text, next_cursor, truncated = _pack(replies, log_id, tail.get("size"))
    return _answer(s, text, next_cursor or cursor, truncated)


def read_output(fetch: Fetch, session: str, cursor: Optional[str] = None) -> Dict[str, Any]:
    """Assistant text newer than ``cursor``; with no cursor, the last reply."""
    s = find(fetch, session)
    return _since(fetch, s, cursor) if cursor else _newest(fetch, s)


def _status(fetch: Fetch, s: Session) -> str:
    sessions, _stale = live_sessions(fetch)
    row = next((x.row for x in sessions if x.session_id == s.session_id), None)
    if row is None:
        raise VoiceToolError(SESSION_ENDED)
    return str(row.get("board_status") or card_status.UNKNOWN)


async def _never_gone() -> bool:
    return False


async def wait_for_reply(
    fetch: Fetch,
    session: str,
    timeout_s: Any = MAX_WAIT_S,
    *,
    caller_gone: Callable[[], Awaitable[bool]] = _never_gone,
    sleep: Callable[[float], Awaitable[None]] = anyio.sleep,
    clock: Callable[[], float] = time.monotonic,
) -> Dict[str, Any]:
    """Block until the session's turn ends or ``timeout_s`` (at most
    :data:`MAX_WAIT_S`) passes, then answer like :func:`read_output` with the
    text written meanwhile.

    The turn has ended when the Board's status says so and either the session
    was seen working first or it has written something new; a session that
    was already idle and stays silent waits out the timeout. The poll stops
    as soon as ``caller_gone`` says the voice chat went away.
    """
    try:
        timeout = float(timeout_s)
    except (TypeError, ValueError):
        timeout = MAX_WAIT_S
    timeout = max(POLL_S, min(timeout, MAX_WAIT_S))
    s = await anyio.to_thread.run_sync(find, fetch, session)
    start = (await anyio.to_thread.run_sync(_newest, fetch, s)).get("cursor")
    deadline = clock() + timeout
    seen_working = False

    def latest() -> Dict[str, Any]:
        return _since(fetch, s, start) if start else _newest(fetch, s)

    while True:
        status = await anyio.to_thread.run_sync(_status, fetch, s)
        if status in card_status.TURN_ENDED:
            answer = await anyio.to_thread.run_sync(latest)
            if seen_working or answer.get("text"):
                return {**answer, "timed_out": False}
        elif status != card_status.UNKNOWN:
            seen_working = True
        if clock() >= deadline:
            answer = await anyio.to_thread.run_sync(latest)
            return {**answer, "timed_out": True}
        if await caller_gone():
            return {"session": s.short, "name": s.name, "text": "", "cursor": start, "timed_out": False,
                    "message": "The caller went away; stopped waiting."}
        await sleep(POLL_S)

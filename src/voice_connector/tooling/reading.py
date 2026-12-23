"""``read_output`` and ``wait_for_reply``: a session's assistant text, newer
than a cursor.

The cursor is opaque to the caller and carries the transcript route's
``log_id`` and a byte offset (``after=``). A cursor from a history that has
since been replaced (another ``log_id``, or the route's own ``reset``) answers
``reset: true`` with the newest reply. Only assistant text is returned: tool
calls, thinking and the owner's own prompts are left out.

Asked for ``history``, :func:`read_output` answers the conversation as the Chat
view shows it instead: the owner's prompts, the automatic ones and the
session's replies, oldest first, never tool calls, thinking or sub-agents.
Older messages are paged with a ``before`` cursor.

For an agent whose history the transcript route cannot read, the text comes
from the Board's exchange route instead, marked ``incomplete``.
"""

from __future__ import annotations

import logging
import time
from typing import Any, Awaitable, Callable, Dict, List, Optional, Set, Tuple

import anyio

from src.board.cards import card_status
from src.voice_connector.answers import (
    SESSION_ENDED,
    SESSIONS_UNREADABLE,
    VoiceToolError,
    read,
)
from src.voice_connector.launcher import Fetch
from src.voice_connector.standing.config import (
    REPLY_TIMEOUT_DEFAULT_S,
    REPLY_TIMEOUT_MAX_S,
)
from src.voice_connector.standing.pacing import Pacing
from src.voice_connector.standing.steps import StepLog
from src.voice_connector.tooling.sessions import SESSIONS, Session, find, live_sessions

logger = logging.getLogger(__name__)

#: Told each new step of a wait (the step, then how many have been seen).
StepSink = Callable[[str, int], Awaitable[None]]

#: The most text one answer carries; past it ``truncated`` is set and the
#: cursor points at what was left out.
TEXT_CAP = 4000
#: ``wait_for_reply`` polls the webapp no faster than this.
POLL_S = 1.0
#: Turns on the newest page: the last reply is in the last few.
_NEWEST_TURNS = 10
_CURSOR_PREFIX = "v1"
#: The ``before`` cursor's prefix: it points back, so it is not a ``v1`` one.
_OLDER_PREFIX = "h1"
#: Messages one history answer asks for when only ``before`` is given, and the
#: most it ever gives.
HISTORY_DEFAULT = 10
HISTORY_MAX = 50
#: A page the route cut short on a long run of tool output is followed by the
#: next older one, at most this many times in one call.
_HISTORY_PAGES = 5
#: How long a wait that answered while the session still worked is picked up
#: by the next one: the assistant calls again within seconds, and an older
#: point would replay a turn the owner already heard.
RESUME_TTL_S = 120.0

#: A wait that ran out of its caller's time with nothing new, sooner than the
#: owner's gap between "still working" updates.
NOTHING_NEW = "Nothing new yet. Say nothing about it and call wait_for_reply again."
# Carried from ``wait_after`` to ``wait_for_reply``, never heard.
_WORKING = "_working"

INCOMPLETE = "This session's history cannot be read directly, so this text may be incomplete."


def make_cursor(log_id: Any, offset: Any, prefix: str = _CURSOR_PREFIX) -> Optional[str]:
    if not log_id or isinstance(offset, bool) or not isinstance(offset, int):
        return None
    return f"{prefix}.{log_id}.{offset}"


def parse_cursor(cursor: str, prefix: str = _CURSOR_PREFIX) -> Tuple[str, int]:
    parts = str(cursor or "").strip().split(".")
    if len(parts) != 3 or parts[0] != prefix or not parts[1] or not parts[2].isdigit():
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


def _message(entry: Any) -> Optional[Dict[str, Any]]:
    """One transcript entry as a history message, or ``None`` for one the Chat
    view does not show as a message (a tool call, thinking, a sub-agent...)."""
    if not isinstance(entry, dict) or entry.get("sidechain") or entry.get("kind") not in ("user", "assistant"):
        return None
    text = str(entry.get("text") or "").strip() or ("(image)" if entry.get("images") else "")
    if not text:
        return None
    if entry["kind"] == "assistant":
        message: Dict[str, Any] = {"from": "session", "text": text}
    elif entry.get("auto"):
        message = {"from": "automatic", "origin": str(entry["auto"]), "text": text}
    else:
        message = {"from": "owner", "text": text}
    if entry.get("truncated") or len(text) > TEXT_CAP:
        message.update(text=text[:TEXT_CAP], truncated=True)
    return message


def _history(fetch: Fetch, s: Session, wanted: int, before: Optional[str]) -> Dict[str, Any]:
    """Up to ``wanted`` messages ending at ``before`` (the newest ones without
    it), together no longer than :data:`TEXT_CAP`."""
    log_id, offset = parse_cursor(before, _OLDER_PREFIX) if before else (None, None)
    taken: List[Dict[str, Any]] = []  # newest first
    used, oldest, cursor, older = 0, None, None, None
    for _ in range(_HISTORY_PAGES):
        params: Dict[str, Any] = {"limit": wanted - len(taken)}
        if offset is not None:
            params["before"] = offset
        page = _transcript(fetch, s, params)
        if page is None:
            answer = _fallback(fetch, s)
            answer["message"] = "Earlier messages cannot be read for this session; this is only its newest reply."
            return answer
        if log_id and page.get("log_id") != log_id:
            answer = _history(fetch, s, wanted, None)
            answer["reset"] = True
            return answer
        log_id = page.get("log_id")
        if offset is None:
            cursor = make_cursor(log_id, page.get("size"))
        full = False
        for entry in reversed(list(page.get("entries") or [])):
            message = _message(entry)
            if message is None:
                continue
            if len(taken) >= wanted or (taken and used + len(message["text"]) > TEXT_CAP):
                full = True
                break
            taken.append(message)
            used += len(message["text"])
            oldest = entry.get("offset")
        older = oldest if full else page.get("next_cursor")
        if full or older is None or len(taken) >= wanted:
            break
        offset = older
    answer = {
        "session": s.short, "name": s.name, "messages": taken[::-1],
        "truncated": any(m.get("truncated") for m in taken),
        "cursor": cursor, "older": make_cursor(log_id, older, _OLDER_PREFIX),
    }
    if not taken:
        answer["message"] = ("No messages here; read older ones with before."
                             if answer["older"] else "There are no messages to read.")
    return answer


def read_output(
    fetch: Fetch,
    session: str,
    cursor: Optional[str] = None,
    history: Optional[int] = None,
    before: Optional[str] = None,
) -> Dict[str, Any]:
    """Assistant text newer than ``cursor``; with no cursor, the last reply.
    With ``history`` or ``before``, the conversation's messages instead."""
    paging = history is not None or bool(before)
    if paging and cursor:
        raise VoiceToolError("Give a cursor for what is new, or history for earlier messages, not both.")
    s = find(fetch, session)
    if paging:
        wanted = HISTORY_DEFAULT if history is None else max(1, min(int(history), HISTORY_MAX))
        return _history(fetch, s, wanted, before)
    return _since(fetch, s, cursor) if cursor else _newest(fetch, s)


def _status(fetch: Fetch, s: Session) -> str:
    sessions, _stale = live_sessions(fetch)
    row = next((x.row for x in sessions if x.session_id == s.session_id), None)
    if row is None:
        raise VoiceToolError(SESSION_ENDED)
    return str(row.get("board_status") or card_status.UNKNOWN)


async def _never_gone() -> bool:
    return False


class ResumePoints:
    """Where the next wait on a session picks up, after one answered while it
    still worked: the cursor that answer ended at, so the steps and text in
    between two calls are heard, not skipped. Also when the owner last heard
    about each session, which the gap between updates counts from."""

    def __init__(self) -> None:
        self._points: Dict[str, Tuple[str, float]] = {}
        self._working: Set[str] = set()
        self._heard: Dict[str, float] = {}

    def keep(self, session_id: str, cursor: Optional[str], now: float, *, if_none: bool = False,
             working: bool = False) -> None:
        """Remember ``cursor``; with ``if_none``, only when no fresher one is
        kept. ``working``: the session was seen working when it was taken."""
        if not cursor or (if_none and self.peek(session_id, now)):
            return
        self._points[session_id] = (cursor, now)
        self._working.discard(session_id)
        if working:
            self._working.add(session_id)

    def was_working(self, session_id: str, now: float) -> bool:
        return self.peek(session_id, now) is not None and session_id in self._working

    def heard(self, session_id: str, now: float) -> None:
        self._heard[session_id] = now

    def heard_at(self, session_id: str) -> Optional[float]:
        return self._heard.get(session_id)

    def forget_heard(self, session_id: str) -> None:
        self._heard.pop(session_id, None)

    def peek(self, session_id: str, now: float) -> Optional[str]:
        point = self._points.get(session_id)
        if point is None or now - point[1] > RESUME_TTL_S:
            return None
        return point[0]

    def take(self, session_id: str, now: float) -> Optional[str]:
        cursor = self.peek(session_id, now)
        self._points.pop(session_id, None)
        return cursor


def wait_seconds(timeout_s: Any, default_s: float) -> float:
    """The wait a caller asked for, within the connector's bounds;
    ``default_s`` (the connector setting) when none or no number was given."""
    try:
        timeout = float(timeout_s) if timeout_s is not None else float(default_s)
    except (TypeError, ValueError):
        timeout = float(default_s)
    return float(max(POLL_S, min(timeout, REPLY_TIMEOUT_MAX_S)))


def start_cursor(fetch: Fetch, s: Session) -> Optional[str]:
    """Where a wait starts reading: the end of what the session has written so
    far. Taken before a message is sent, so a fast reply is never skipped."""
    return _newest(fetch, s).get("cursor")


async def wait_for_reply(
    fetch: Fetch,
    session: str,
    timeout_s: Any = None,
    *,
    default_s: float = REPLY_TIMEOUT_DEFAULT_S,
    steps: bool = False,
    caller_gone: Callable[[], Awaitable[bool]] = _never_gone,
    on_step: Optional[StepSink] = None,
    sleep: Callable[[float], Awaitable[None]] = anyio.sleep,
    clock: Callable[[], float] = time.monotonic,
    resume: Optional[ResumePoints] = None,
    pacing: Pacing = Pacing(),
) -> Dict[str, Any]:
    """Block until the session's turn ends or ``timeout_s`` passes (the
    connector's reply timeout setting, ``default_s``, when none is given),
    then answer like :func:`read_output` with the text written meanwhile.

    A wait called right after one that answered mid-turn picks up where that
    one ended (``resume``, the vendor server's own points); any other starts
    from now."""
    resume = resume if resume is not None else ResumePoints()
    s = await anyio.to_thread.run_sync(find, fetch, session)
    was_working = resume.was_working(s.session_id, clock())
    start = resume.take(s.session_id, clock())
    if start is None:
        start = await anyio.to_thread.run_sync(start_cursor, fetch, s)
    heard_at = resume.heard_at(s.session_id)
    if heard_at is None:
        heard_at = clock()
        resume.heard(s.session_id, heard_at)
    answer = await wait_after(fetch, s, start, wait_seconds(timeout_s, default_s), steps=steps,
                              caller_gone=caller_gone, on_step=on_step, sleep=sleep, clock=clock,
                              pacing=pacing, heard_at=heard_at, was_working=was_working)
    working = bool(answer.pop(_WORKING, False))
    if answer.get("timed_out"):
        resume.keep(s.session_id, answer.get("cursor"), clock(), working=working)
        if "progress" in answer:
            resume.heard(s.session_id, clock())
    else:
        resume.forget_heard(s.session_id)
    return answer


async def wait_after(
    fetch: Fetch,
    s: Session,
    start: Optional[str],
    timeout: float,
    *,
    steps: bool = False,
    caller_gone: Callable[[], Awaitable[bool]] = _never_gone,
    on_step: Optional[StepSink] = None,
    sleep: Callable[[float], Awaitable[None]] = anyio.sleep,
    clock: Callable[[], float] = time.monotonic,
    pacing: Pacing = Pacing(),
    heard_at: Optional[float] = None,
    was_working: bool = False,
) -> Dict[str, Any]:
    """Block until the session's turn ends or ``timeout`` seconds pass, then
    answer with what it wrote after ``start``.

    The turn has ended when the Board's status says so and either the session
    was seen working first (``was_working``: in the wait this one picks up
    from) or it has written something new; a session that
    was already idle and stays silent waits out the timeout. The poll stops
    as soon as ``caller_gone`` says the voice chat went away.

    With ``steps`` (the connector's ``show_steps`` setting) each poll also
    collects the tool calls the session made since the last one, and the
    answer carries ``steps``, every call since ``start`` in order; the wait
    then also answers before the turn ends, after ``pacing.hold_s`` once there
    is a new step or text, or with nothing new once ``pacing.gap_s`` has
    passed since the owner last heard (``heard_at``, else this wait's start).
    One that ends on a session still working says so in ``progress`` and
    ``message``; with nothing new inside the gap it asks for silence instead.
    ``on_step`` is told each new step as it is seen, so a caller that can push
    progress does not wait for the answer.
    """
    begun = clock()
    deadline = begun + timeout
    heard_at = begun if heard_at is None else heard_at
    seen_working = was_working
    log = _step_log(s, start) if steps else None
    told = 0

    def latest() -> Dict[str, Any]:
        return _since(fetch, s, start) if start else _newest(fetch, s)

    while True:
        if log is not None:
            await anyio.to_thread.run_sync(log.poll, fetch)
            told = await _tell_new_steps(log, on_step, told)
        status = await anyio.to_thread.run_sync(_status, fetch, s)
        if status in card_status.TURN_ENDED:
            answer = await anyio.to_thread.run_sync(latest)
            if seen_working or answer.get("text"):
                return {**answer, "timed_out": False, **_steps_part(log)}
        elif status != card_status.UNKNOWN:
            seen_working = True
        now = clock()
        news = log is not None and bool(log.steps or log.wrote)
        gap_over = now - heard_at >= pacing.gap_s
        due = log is not None and now - begun >= pacing.hold_s and (news or gap_over)
        if due or now >= deadline:
            answer = {**await anyio.to_thread.run_sync(latest), "timed_out": True, **_steps_part(log),
                      _WORKING: seen_working}
            if log is not None and (seen_working or log.working):
                if news or gap_over:
                    answer["progress"] = log.progress(now - begun)
                    answer["message"] = (f"{answer['progress']} Say this, then call wait_for_reply again for the "
                                         "next update.")
                else:
                    answer["message"] = NOTHING_NEW
            return answer
        if await caller_gone():
            return {"session": s.short, "name": s.name, "text": "", "cursor": start, "timed_out": False,
                    "message": "The caller went away; stopped waiting."}
        await sleep(POLL_S)


async def _tell_new_steps(log: StepLog, on_step: Optional[StepSink], told: int) -> int:
    """Hand ``on_step`` the steps seen since the last poll; how many have been
    handed over. The sink is extra, so a failing one never stops a wait."""
    if on_step is None:
        return told
    for number, step in enumerate(log.steps[told:], start=told + 1):
        try:
            await on_step(step, number)
        except Exception as exc:  # noqa: BLE001 - progress is extra and never ends a wait
            logger.info(f"ℹ️ voice connector: a step was not pushed: {exc}")
            break
    return len(log.steps)


def _step_log(s: Session, start: Optional[str]) -> StepLog:
    """A step log reading forward from where the wait starts."""
    try:
        offset: Optional[int] = parse_cursor(start)[1] if start else None
    except VoiceToolError:
        offset = None
    return StepLog(s.session_id, offset)


def _steps_part(log: Optional[StepLog]) -> Dict[str, Any]:
    """``steps`` for an answer when the setting is on; nothing when off, so
    the answer is unchanged."""
    return {"steps": log.recent()} if log is not None else {}

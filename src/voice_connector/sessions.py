"""The session read tools: ``list_sessions``, ``list_pending_prompts`` and
``read_chief_plan``, and the rule every tool uses to name a session.

A session is named by the short id ``list_sessions`` gives, by a name that
matches exactly one session, or by the word ``chief``. A channel session (a
Telegram bridge) is spoken of as one everywhere, so it is never taken for a
coding session, and is also named by its profile ("house", "telegram house",
"the Telegram lane on house"). An unknown or ambiguous
name is an error that lists the candidates; nothing here ever guesses.

Every fact comes from a launcher route (``/api/claude-code/sessions``,
``/api/board``, ``/api/board/chief-plan``, a session's ``plan-picker`` and
``permission-prompt``); the status words are the Board's own
(``src/board/card_status.py``).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Dict, Iterable, List, Optional, Tuple

from src.board import card_status, owner_sessions
from src.voice_connector.answers import (
    SESSIONS_UNREADABLE,
    VoiceToolError,
    age_words,
    clip,
    read,
    short_id,
)
from src.voice_connector.launcher import Fetch

SESSIONS = "/api/claude-code/sessions"
BOARD = "/api/board"
CHIEF_PLAN = "/api/board/chief-plan"

CHIEF = "chief"

#: How each Board status is spoken.
STATUS_WORDS = {
    card_status.WORKING: "working",
    card_status.UNKNOWN: "status unknown",
    card_status.IDLE: "idle",
    card_status.WAITING_ON_TASK: "waiting on its own background task",
    card_status.STALLED: "stalled",
    card_status.AWAITING_DECISION: "waiting for your decision",
    card_status.TOOL_PENDING: "running a tool",
    card_status.IDLE_FINISHED: "finished",
    card_status.AWAITING_INPUT: "waiting for your reply",
}

# How many candidates an unknown-name error reads out: enough to pick from by
# voice, not a recitation of every session.
_CANDIDATES_SPOKEN = 10
_SUMMARY_CAP = 160
# The head of the chief's queue: what it does next, not its whole backlog.
_QUEUE_SPOKEN = 10
_LIVE_TITLE_LEAD = re.compile(r"^[^\w]+", re.UNICODE)


@dataclass(frozen=True)
class Session:
    """One live session as the tools speak of it."""

    session_id: str
    short: str
    name: str
    row: Dict[str, Any]

    @property
    def is_chief(self) -> bool:
        return str(self.row.get("label") or "").strip().lower() == CHIEF

    @property
    def channel(self) -> Optional[str]:
        """The profile of a channel session, ``None`` for any other session."""
        return owner_sessions.channel_profile(self.row)

    def aliases(self) -> List[str]:
        """The names besides :attr:`name` this session answers to, lowercased."""
        if not self.channel:
            return []
        profile = self.channel.lower()
        spoken = profile.replace("-", " ")
        return [profile, spoken, f"telegram {spoken}", f"telegram:{profile}", f"telegram lane on {spoken}",
                f"the telegram lane on {spoken}", f"telegram channel session {spoken}"]


def display_name(row: Dict[str, Any]) -> str:
    """The session's name as the Coding tab shows it, simplified: the manual
    title, the shared name, the agent's own title, the first prompt, the
    launch name, then the project folder."""
    live = _LIVE_TITLE_LEAD.sub("", str(row.get("live_title") or "")).strip()
    for value in (
        row.get("manual_title"), row.get("shared_name"), live,
        row.get("prompt_title"), row.get("name"), row.get("issue"),
    ):
        text = str(value or "").strip()
        if text:
            return clip(text, 80)
    project = str(row.get("project_dir") or "").replace("\\", "/").rstrip("/").rsplit("/", 1)[-1]
    return project or "session"


def _project(row: Dict[str, Any]) -> str:
    return str(row.get("project_dir") or "").replace("\\", "/").rstrip("/").rsplit("/", 1)[-1]


def channel_name(profile: str) -> str:
    """How a channel session is spoken of: by its kind and profile."""
    return f"the Telegram channel session {profile.replace('-', ' ')}"


def _session(row: Dict[str, Any]) -> Session:
    sid = str(row.get("session_id") or "")
    profile = owner_sessions.channel_profile(row)
    name = channel_name(profile) if profile else display_name(row)
    return Session(session_id=sid, short=short_id(sid), name=name, row=row)


def live_sessions(fetch: Fetch) -> tuple[List[Session], bool]:
    """``(sessions, stale)`` from the launcher's list.

    The list route answers an empty list when it cannot reach the
    session-host, so an empty answer is checked against the Board's
    ``live_sessions.available`` before it is spoken as "no sessions".
    """
    listing = read(fetch, SESSIONS)
    rows = [r for r in listing.get("sessions") or [] if isinstance(r, dict) and r.get("session_id")]
    if not rows:
        board = read(fetch, BOARD)
        if (board.get("live_sessions") or {}).get("available") is False:
            raise VoiceToolError(SESSIONS_UNREADABLE)
    return [_session(r) for r in rows], bool(listing.get("stale"))


def _candidates(sessions: Iterable[Session]) -> str:
    named = [f"{s.short} {s.name}" for s in sessions]
    shown = "; ".join(named[:_CANDIDATES_SPOKEN])
    more = len(named) - _CANDIDATES_SPOKEN
    return shown + (f"; and {more} more" if more > 0 else "")


def resolve(sessions: List[Session], ref: str) -> Session:
    """The one session ``ref`` names, or a :class:`VoiceToolError` that lists
    the candidates."""
    wanted = " ".join(str(ref or "").split()).lower()
    if not wanted:
        raise VoiceToolError("Say which session: its short id, its name, or chief.")
    if not sessions:
        raise VoiceToolError("No sessions are running.")
    if wanted == CHIEF:
        chiefs = [s for s in sessions if s.is_chief]
        if len(chiefs) == 1:
            return chiefs[0]
        if not chiefs:
            raise VoiceToolError("The chief is not running.")
        raise VoiceToolError(f"More than one chief is running: {_candidates(chiefs)}.")
    by_id = [s for s in sessions if s.session_id.lower().startswith(wanted)] if len(wanted) >= 4 else []
    if len(by_id) == 1:
        return by_id[0]
    by_name = [s for s in sessions if s.name.lower() == wanted or wanted in s.aliases()]
    if len(by_name) == 1:
        return by_name[0]
    clashing = by_name or by_id
    if clashing:
        raise VoiceToolError(f"More than one session is called that: {_candidates(clashing)}. Say the short id.")
    raise VoiceToolError(f"No session is called {ref}. The sessions are: {_candidates(sessions)}.")


def find(fetch: Fetch, ref: str) -> Session:
    sessions, _stale = live_sessions(fetch)
    return resolve(sessions, ref)


def cards_by_session(board: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    columns = board.get("columns") or {}
    cards: Dict[str, Dict[str, Any]] = {}
    for column in ("claude_turn", "your_turn"):
        for card in columns.get(column) or []:
            if isinstance(card, dict) and card.get("session_id"):
                cards[str(card["session_id"])] = card
    return cards


def _summary_line(card: Optional[Dict[str, Any]], needs_you: bool) -> str:
    summary = (card or {}).get("summary") or {}
    if needs_you and summary.get("needs"):
        return clip(summary["needs"], _SUMMARY_CAP)
    return clip(summary.get("text") or "", _SUMMARY_CAP)


def list_sessions(fetch: Fetch) -> Dict[str, Any]:
    sessions, stale = live_sessions(fetch)
    if not sessions:
        return {"count": 0, "sessions": [], "message": "No sessions are running."}
    try:
        cards = cards_by_session(read(fetch, BOARD))
    except VoiceToolError:
        cards = {}
    out = []
    for s in sessions:
        card = cards.get(s.session_id)
        status = str((card or {}).get("status") or s.row.get("board_status") or card_status.UNKNOWN)
        needs_you = status in card_status.NEEDS_HUMAN
        entry = {
            "id": s.short,
            "name": s.name,
            "project": _project(s.row),
            "agent": str(s.row.get("agent") or ""),
            "model": str(s.row.get("model") or ""),
            "status": STATUS_WORDS.get(status, status),
            "needs_you": needs_you,
            "summary": _summary_line(card, needs_you),
            "age": age_words((card or {}).get("age_seconds", s.row.get("board_age_seconds"))),
        }
        if s.is_chief:
            entry["chief"] = True
        if s.channel:
            entry["channel"] = s.channel
            entry["kind"] = "Telegram channel session"
        out.append(entry)
    answer: Dict[str, Any] = {"count": len(out), "sessions": out}
    if stale:
        answer["message"] = "The launcher's session list is a little out of date."
    return answer


def _option_labels(options: Any) -> List[str]:
    labels = []
    for option in options or []:
        label = option.get("label") if isinstance(option, dict) else option
        if label:
            labels.append(clip(label, 80))
    return labels


def _session_prompt(fetch: Fetch, s: Session, card: Dict[str, Any]) -> Dict[str, Any]:
    status = str(card.get("status") or "")
    decision = card.get("decision")
    prompt: Dict[str, Any] = {"session": s.short, "name": s.name}
    if s.channel:
        prompt["channel"] = s.channel
    if decision == "plan":
        picker = read(fetch, f"{SESSIONS}/{s.session_id}/plan-picker")
        prompt["kind"] = "plan"
        prompt["text"] = clip(picker.get("plan") or "It is waiting for its plan to be approved.", 300)
        prompt["options"] = _option_labels(picker.get("options")) if picker.get("showing") else []
    elif decision == "permission":
        perm = read(fetch, f"{SESSIONS}/{s.session_id}/permission-prompt")
        prompt["kind"] = "permission"
        text = " ".join(str(perm.get(k) or "") for k in ("title", "question")).strip()
        prompt["text"] = clip(text or "It is waiting on a permission prompt.", 300)
        prompt["options"] = _option_labels(perm.get("options")) if perm.get("showing") else []
    elif decision == "question":
        prompt["kind"] = "question"
        prompt["text"] = _summary_line(card, True) or "It asked a question."
    elif status == card_status.AWAITING_INPUT:
        prompt["kind"] = "reply"
        prompt["text"] = _summary_line(card, False) or "It is waiting for your reply."
    else:
        prompt["kind"] = "stalled" if status == card_status.STALLED else "decision"
        prompt["text"] = _summary_line(card, True) or STATUS_WORDS.get(status, status)
    return prompt


def _chief_questions(fetch: Fetch) -> List[str]:
    return _open_questions(read(fetch, CHIEF_PLAN))


def question_key(item: Dict[str, Any], index: int) -> str:
    """A chief question's key: its own id, else its place in the plan's list
    (``src/chief/answers.py`` and the Board's ``chief-keys.js``)."""
    return str(item.get("id") or "") or str(index)


def open_chief_questions(plan: Dict[str, Any]) -> List[Tuple[int, Dict[str, Any]]]:
    """``(index, item)`` for each of the plan's questions no device has
    answered yet, in the order they are read out (src/chief/answers.py's rule)."""
    if plan.get("state") != "ok":
        return []
    answered = set(plan.get("answered") or [])
    waiting = plan.get("waiting_on_roberto") or []  # term-name-exempt: the plan format's own field name
    return [(i, item) for i, item in enumerate(waiting)
            if isinstance(item, dict) and question_key(item, i) not in answered
            and (item.get("question") or item.get("text"))]


def _open_questions(plan: Dict[str, Any]) -> List[str]:
    return [clip(item.get("question") or item.get("text"), 200) for _i, item in open_chief_questions(plan)]


def waiting_owner_checks(board: Dict[str, Any]) -> List[Dict[str, Any]]:
    """The owner checks still waiting, as the Board counts them
    (``owner-needs.js`` ``ownerItemWaiting``)."""
    items = (board.get("owner_checks") or {}).get("items") or []
    return [it for it in items if isinstance(it, dict) and it.get("ref")
            and (it["counted"] if isinstance(it.get("counted"), bool) else not it.get("mark"))]


def _owner_checks(board: Dict[str, Any]) -> List[str]:
    out = []
    for item in waiting_owner_checks(board):
        reason = clip(item.get("reason") or "", 160)
        out.append(clip(f"{item.get('ref')}: {item.get('title') or ''}", 120) + (f" ({reason})" if reason else ""))
    return out


def list_pending_prompts(fetch: Fetch, session: Optional[str] = None) -> Dict[str, Any]:
    """What waits on the owner: each session's question, plan or permission
    prompt, and (unless one session is named) the chief's open questions and
    the owner checks."""
    sessions, _stale = live_sessions(fetch)
    only = resolve(sessions, session) if session else None
    board = read(fetch, BOARD)
    cards = cards_by_session(board)
    prompts = []
    for s in sessions:
        if only is not None and s.session_id != only.session_id:
            continue
        card = cards.get(s.session_id)
        if card and card.get("status") in card_status.NEEDS_HUMAN:
            prompts.append(_session_prompt(fetch, s, card))
    answer: Dict[str, Any] = {"prompts": prompts}
    if only is not None:
        answer["session"] = only.short
    if only is None or only.is_chief:
        answer["chief_questions"] = _chief_questions(fetch)
    if only is None:
        answer["owner_checks"] = _owner_checks(board)
    if not any(answer.get(k) for k in ("prompts", "chief_questions", "owner_checks")):
        answer["message"] = (
            f"Nothing in {only.name} is waiting on you." if only else "Nothing is waiting on you."
        )
    return answer


def read_chief_plan(fetch: Fetch) -> Dict[str, Any]:
    """The chief's plan as short lines: its lanes, its queue, its questions."""
    plan = read(fetch, CHIEF_PLAN)
    state = plan.get("state")
    if state == "empty":
        return {"lines": [], "message": "The chief's plan is empty."}
    if state != "ok":
        return {"lines": [], "message": "The chief's plan cannot be read right now."}
    lines: List[str] = []
    for lane in plan.get("lanes") or []:
        lines.append(clip(f"Lane: {lane.get('repo') or ''} {lane.get('item') or ''}, {lane.get('status') or 'no status'}", 160))
    for row in (plan.get("queue") or [])[:_QUEUE_SPOKEN]:
        ref = str(row.get("ref") or "")
        if ref.startswith("#"):
            ref = f"{row.get('repo') or ''}{ref}"
        title = row.get("title") or row.get("note") or ""
        status = row.get("status") or ""
        lines.append(clip(f"Queued: {ref} {title}" + (f", {status}" if status else ""), 160))
    for question in _open_questions(plan):
        lines.append(f"Question for you: {question}")
    return {"lines": lines}

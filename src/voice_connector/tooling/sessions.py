"""The session read tools: ``list_sessions``, ``find_session``,
``list_pending_prompts`` and ``read_chief_plan``, and the rule every tool uses to name a session.

A session is named by the short id ``list_sessions`` gives, by a name that
matches exactly one session, or by the word ``chief``. A channel session (a
Telegram bridge) is spoken of as one everywhere, so it is never taken for a
coding session, and is also named by its profile ("house", "telegram house",
"the Telegram lane on house"). An unknown or ambiguous
name is an error that lists the candidates; nothing here ever guesses.

Every fact comes from a launcher route (``/api/claude-code/sessions``,
``/api/board``, ``/api/board/chief-plan``, a session's ``plan-picker`` and
``permission-prompt``); the status words are the Board's own
(``src/board/cards/card_status.py``).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Dict, Iterable, List, Optional, Tuple

from src.board.cards import backlog_buckets, card_status
from src.board.owner import owner_sessions
from src.chief.planning.queue_status import QueueStatus, queue_status
from src.voice_connector.answers import (
    SESSIONS_UNREADABLE,
    VoiceToolError,
    age_words,
    clip,
    paged,
    read,
    short_id,
)
from src.voice_connector.board_load import (
    LOADING,
    READY,
    BoardRead,
    not_ready_message,
    read_board,
)
from src.voice_connector.launcher import Fetch
from src.voice_connector.tooling.waiting_items import (
    UNKNOWN,
    capped,
    chief_question,
    owner_check,
    pending_questions,
    queue_row,
    round_questions,
    session_question,
)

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
#: Enough turns back to find a question the session is still waiting on: it is
#: the newest thing the agent wrote.
QUESTION_TURNS = 10
# A queue row with one of these is finished work, never read out.
_DONE_STATUSES = frozenset({QueueStatus.MERGED.value, QueueStatus.CLOSED.value})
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


_LINK_UNKNOWN = "The Board cannot be read right now, so conversation links are not known."


def _whereabouts(s: Session, card: Optional[Dict[str, Any]]) -> Dict[str, str]:
    """Where to find a session again: its working folder and its Board card's
    conversation link. A value nobody has is left out, never made up."""
    found = {"folder": str(s.row.get("project_dir") or ""), "link": str((card or {}).get("web_url") or "")}
    return {key: value for key, value in found.items() if value}


def find_session(fetch: Fetch, ref: str) -> Dict[str, Any]:
    s = find(fetch, ref)
    answer: Dict[str, Any] = {"session": s.short, "name": s.name}
    try:
        card = cards_by_session(read(fetch, BOARD)).get(s.session_id)
    except VoiceToolError:
        card = None
        answer["message"] = _LINK_UNKNOWN
    answer.update(_whereabouts(s, card))
    return answer


def list_sessions(fetch: Fetch) -> Dict[str, Any]:
    sessions, stale = live_sessions(fetch)
    if not sessions:
        return {"count": 0, "sessions": [], "message": "No sessions are running."}
    notes = []
    try:
        cards = cards_by_session(read(fetch, BOARD))
    except VoiceToolError:
        cards = {}
        notes.append(_LINK_UNKNOWN)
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
            **_whereabouts(s, card),
        }
        if s.is_chief:
            entry["chief"] = True
        if s.channel:
            entry["channel"] = s.channel
            entry["kind"] = "Telegram channel session"
        out.append(entry)
    answer: Dict[str, Any] = {"count": len(out), "sessions": out}
    if stale:
        notes.insert(0, "The launcher's session list is a little out of date.")
    if notes:
        answer["message"] = " ".join(notes)
    return answer


def _option_labels(options: Any) -> List[str]:
    labels = []
    for option in options or []:
        label = option.get("label") if isinstance(option, dict) else option
        if label:
            labels.append(clip(label, 80))
    return labels


def _asked(fetch: Fetch, s: Session) -> Any:
    """The questions a session waits on, in full and numbered across its
    calls; unknown when its transcript could not be read or does not show them."""
    try:
        body = read(fetch, f"{SESSIONS}/{s.session_id}/transcript", {"limit": QUESTION_TURNS})
    except VoiceToolError:
        return UNKNOWN
    calls = pending_questions([e for e in body.get("entries") or [] if isinstance(e, dict)])
    if not body.get("available") or not calls:
        return UNKNOWN
    return [{"number": q["number"], "group": q["group"], **session_question(q["question"])}
            for q in round_questions(calls)]


def _round_words(questions: List[Dict[str, Any]]) -> str:
    """How a round of several questions is announced: the count first, then
    the groups, which is how many calls the terminal asks them in."""
    groups = max(q["group"] for q in questions)
    count = f"{len(questions)} questions"
    return count + (f", in {groups} groups" if groups > 1 else "")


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
        prompt["detail"] = capped(picker.get("plan")) or UNKNOWN
        prompt["options"] = _option_labels(picker.get("options")) if picker.get("showing") else UNKNOWN
    elif decision == "permission":
        perm = read(fetch, f"{SESSIONS}/{s.session_id}/permission-prompt")
        prompt["kind"] = "permission"
        text = " ".join(str(perm.get(k) or "") for k in ("title", "question")).strip()
        prompt["text"] = clip(text or "It is waiting on a permission prompt.", 300)
        prompt["detail"] = capped(perm.get("text")) or UNKNOWN
        prompt["options"] = _option_labels(perm.get("options")) if perm.get("showing") else UNKNOWN
    elif decision == "question":
        prompt["kind"] = "question"
        prompt["text"] = _summary_line(card, True) or "It asked a question."
        prompt["questions"] = _asked(fetch, s)
        if isinstance(prompt["questions"], list) and len(prompt["questions"]) > 1:
            prompt["text"] = (f"{_round_words(prompt['questions'])} are waiting: read them one at a time with their "
                              "options and the recommended one, then answer with answer_questions.")
    elif status == card_status.AWAITING_INPUT:
        prompt["kind"] = "reply"
        prompt["text"] = _summary_line(card, False) or "It is waiting for your reply."
    else:
        prompt["kind"] = "stalled" if status == card_status.STALLED else "decision"
        prompt["text"] = _summary_line(card, True) or STATUS_WORDS.get(status, status)
    return prompt


def question_key(item: Dict[str, Any], index: int) -> str:
    """A chief question's key: its own id, else its place in the plan's list
    (``src/chief/planning/answers.py`` and the Board's ``chief-keys.js``)."""
    return str(item.get("id") or "") or str(index)


def open_chief_questions(plan: Dict[str, Any]) -> List[Tuple[int, Dict[str, Any]]]:
    """``(index, item)`` for each of the plan's questions no device has
    answered yet, in the order they are read out (src/chief/planning/answers.py's rule)."""
    if plan.get("state") != "ok":
        return []
    answered = set(plan.get("answered") or [])
    waiting = plan.get("waiting_on_roberto") or []  # term-name-exempt: the plan format's own field name
    return [(i, item) for i, item in enumerate(waiting)
            if isinstance(item, dict) and question_key(item, i) not in answered
            and (item.get("question") or item.get("text"))]


def _chief_questions(plan: Dict[str, Any]) -> Any:
    """The open questions in full, numbered as ``answer_chief`` counts them;
    unknown when the plan could not be read, which is not "none"."""
    if plan.get("state") not in ("ok", "empty"):
        return UNKNOWN
    return [chief_question(item, number)
            for number, (_i, item) in enumerate(open_chief_questions(plan), start=1)]


def waiting_owner_checks(board: Dict[str, Any]) -> List[Dict[str, Any]]:
    """The owner checks still waiting, as the Board counts them
    (``owner-needs.js`` ``ownerItemWaiting``)."""
    items = (board.get("owner_checks") or {}).get("items") or []
    return [it for it in items if isinstance(it, dict) and it.get("ref")
            and (it["counted"] if isinstance(it.get("counted"), bool) else not it.get("mark"))]


def _owner_checks(board: Dict[str, Any], loaded: BoardRead) -> Tuple[Any, List[str]]:
    """``(checks, notes)``: the waiting owner checks in full, unknown before a
    list has landed, and what to say about a list that is not whole."""
    section = board.get("owner_checks") or {}
    if loaded.state != READY:
        return (LOADING if loaded.state == LOADING else UNKNOWN), [not_ready_message(loaded, "the owner checks")]
    notes = []
    if section.get("error"):
        notes.append("The last refresh of the owner checks failed, so they may be out of date.")
    repos = [str(u.get("repo") or "?") for u in section.get("unknown") or [] if isinstance(u, dict)]
    if repos:
        notes.append(f"The owner checks of {clip(', '.join(repos), 160)} could not be read, so there may be more.")
    return [owner_check(item) for item in waiting_owner_checks(board)], notes


def list_pending_prompts(fetch: Fetch, session: Optional[str] = None) -> Dict[str, Any]:
    """What waits on the owner: each session's question, plan or permission
    prompt, and (unless one session is named) the chief's open questions and
    the owner checks, each with everything the Board's answer sheet shows."""
    sessions, _stale = live_sessions(fetch)
    only = resolve(sessions, session) if session else None
    loaded = read_board(fetch, "owner_checks")
    board = loaded.board
    cards = cards_by_session(board)
    prompts = []
    for s in sessions:
        if only is not None and s.session_id != only.session_id:
            continue
        card = cards.get(s.session_id)
        if card and card.get("status") in card_status.NEEDS_HUMAN:
            prompts.append(_session_prompt(fetch, s, card))
    answer: Dict[str, Any] = {"prompts": prompts}
    notes: List[str] = []
    if only is not None:
        answer["session"] = only.short
    if only is None or only.is_chief:
        answer["chief_questions"] = _chief_questions(read(fetch, CHIEF_PLAN))
        if answer["chief_questions"] == UNKNOWN:
            notes.append("The chief's plan cannot be read right now, so its questions are not known.")
    if only is None:
        answer["owner_checks"], check_notes = _owner_checks(board, loaded)
        notes.extend(check_notes)
    if notes:
        answer["message"] = " ".join(notes)
    elif not any(answer.get(k) for k in ("prompts", "chief_questions", "owner_checks")):
        answer["message"] = (
            f"Nothing in {only.name} is waiting on you." if only else "Nothing is waiting on you."
        )
    return answer


def _backlog_places(fetch: Fetch) -> Tuple[Dict[backlog_buckets.Key, str], Optional[BoardRead]]:
    """Each open issue's Backlog bucket, as the Board stamped it. Empty when
    the Board cannot be read or its Backlog has no buckets yet."""
    try:
        loaded = read_board(fetch, "github")
    except VoiceToolError:
        return {}, None
    columns = loaded.board.get("columns") or {}
    places: Dict[backlog_buckets.Key, str] = {}
    for card in columns.get("backlog") or []:
        key = backlog_buckets.issue_key(f"#{card.get('number')}", card.get("repo"))
        if key and card.get("bucket"):
            places[key] = card["bucket"]
    return places, loaded


def _queue_group(row: Dict[str, Any], bucket: Optional[str]) -> str:
    """Which count an unfinished queue row belongs to. The Board's bucket wins
    where it says more than the row; a row the chief set aside is never queued."""
    status = queue_status(row)
    if bucket == backlog_buckets.IN_PROGRESS:
        return "in_progress"
    if bucket == backlog_buckets.WAITING or status is QueueStatus.WAITING_ROBERTO:  # term-name-exempt: the plan format's own status name
        return "waiting"
    if bucket in (backlog_buckets.BLOCKED, backlog_buckets.UMBRELLA) or status is QueueStatus.PARKED:
        return "parked"
    if status in (QueueStatus.BUILDING, QueueStatus.GATE):
        return "in_progress"
    return "queued"


def _group_queue(
    rows: Iterable[Dict[str, Any]], places: Dict[backlog_buckets.Key, str],
) -> Dict[str, List[Dict[str, Any]]]:
    """The plan's unfinished rows in plan order, one per issue, by group."""
    groups: Dict[str, List[Dict[str, Any]]] = {"queued": [], "in_progress": [], "waiting": [], "parked": []}
    seen = set()
    for row in rows:
        key = backlog_buckets.issue_key(row.get("ref"), row.get("repo"))
        if key is not None:
            if key in seen:
                continue
            seen.add(key)
        if str(row.get("status") or "").lower() in _DONE_STATUSES:
            continue
        groups[_queue_group(row, places.get(key) if key else None)].append(row)
    return groups


def _row_line(lead: str, row: Dict[str, Any]) -> str:
    ref = str(row.get("ref") or "")
    if ref.startswith("#"):
        ref = f"{row.get('repo') or ''}{ref}"
    line = f"{lead}: {ref} {row.get('title') or row.get('note') or ''}"
    status = row.get("status") or ""
    # The lead already says the two plain statuses.
    if status and queue_status(row) not in (QueueStatus.QUEUED, QueueStatus.WAITING_ROBERTO):  # term-name-exempt: the plan format's own status name
        line += f", {status}"
    return clip(line, 160)


def read_chief_plan(fetch: Fetch, page: Any = 1) -> Dict[str, Any]:
    """The chief's plan as short lines: the queue's counts, its lanes, one
    page of what is queued, what waits on the owner and its questions. A later
    page holds only the counts and the queued rows. The first page also carries
    what waits on the owner in full, beside its lines."""
    plan = read(fetch, CHIEF_PLAN)
    state = plan.get("state")
    if state == "empty":
        return {"lines": [], "message": "The chief's plan is empty."}
    if state != "ok":
        return {"lines": [], "questions": UNKNOWN, "message": "The chief's plan cannot be read right now."}
    places, loaded = _backlog_places(fetch)
    groups = _group_queue(plan.get("queue") or [], places)
    counts = {name: len(rows) for name, rows in groups.items()}
    shown, info = paged(groups["queued"], page, None, None, "queued items")
    first = info["page"] == 1
    lines = [f"Chief's queue: {counts['queued']} queued, {counts['in_progress']} in progress, "
             f"{counts['waiting']} waiting on you, {counts['parked']} parked."]
    if first:
        for lane in plan.get("lanes") or []:
            lines.append(clip(
                f"Lane: {lane.get('repo') or ''} {lane.get('item') or ''}, {lane.get('status') or 'no status'}", 160))
    lines.extend(_row_line("Queued", row) for _number, row in shown)
    more = counts["queued"] - (shown[-1][0] if shown else 0)
    if more:
        lines.append(f"And {more} more queued: ask for page {info['page'] + 1}.")
    if first:
        lines.extend(_row_line("Waiting on you", row) for row in groups["waiting"])
        lines.extend(f"Question for you: {clip(item.get('question') or item.get('text'), 200)}"
                     for _i, item in open_chief_questions(plan))
    answer: Dict[str, Any] = {"lines": lines, "counts": counts, "page": info["page"], "pages": info["pages"]}
    if first:
        answer["waiting"] = [queue_row(row) for row in groups["waiting"]]
        answer["questions"] = _chief_questions(plan)
    if not places:
        said = not_ready_message(loaded, "the Backlog") if loaded and loaded.state != READY else "The Backlog is not loaded."
        answer["message"] = f"{said} These are counted by the plan's own status."
    return answer

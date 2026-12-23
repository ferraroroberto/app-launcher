"""Structured steers for a running session: Pause, Continue and Restart.

The Board drawer's buttons send fixed text, never text the client wrote, so
the words a lane receives live here and nowhere else. Delivery goes through
the session-host's own input path, and its verdict decides what the card
says: a send that was not confirmed stays visibly unconfirmed and is never
sent again automatically. Only the owner's next tap sends another.

A sent Pause is remembered per launcher session id in a small store, so a
reload or a second device shows the same state. The record holds when the
Pause was sent and how its delivery went. The card reads ``paused`` only once
the lane's turn has ended after that moment; until then it reads ``sent``.
Continue, Restart and the session ending clear it.

Store: ``webapp/lane-pauses.json``, gitignored, atomically replaced, beside
the launcher's other runtime state. Shape:
``{"<session id>": {"sent_at": <epoch s>, "delivery": "<delivery>",
"reason": "<text>"}}``. A missing or corrupt file reads as no pauses, so
damage can only show a lane as running, never hide a pause that failed.
A failed write raises :class:`OSError` to the route.
"""

from __future__ import annotations

import logging
import threading
import time
from pathlib import Path
from typing import AbstractSet, Any, Dict, List, Mapping, Optional

from src import runtime_files
from src._json_io import atomic_write_json, read_json_or
from src.board.cards import card_status
from src.board.live.state import parse_iso
from src.board.live.transcript import _ExchangeTail
from src.board.owner.owner_sessions import CHANNEL_LABEL_PREFIX

logger = logging.getLogger(__name__)

PROJECT_ROOT = Path(__file__).resolve().parents[3]

# Module-level so tests redirect it at a tmp_path (tests/conftest.py).
LANE_PAUSES_FILE = PROJECT_ROOT / "webapp" / "lane-pauses.json"

PAUSE = "pause"
CONTINUE = "continue"
ACTIONS = (PAUSE, CONTINUE)

# The steer texts. Plain ASCII with no double quote, because the restart text
# rides on a launch command line as one quoted argument.
STEER_TEXT: Dict[str, str] = {
    PAUSE: (
        "Pause from the Board: stop at the next safe point. Keep the worktree "
        "and branch as they are and merge nothing. Say where you are and what "
        "is left, then wait for a message before doing anything else."
    ),
    CONTINUE: (
        "Continue from the Board: carry on with the work from where you paused."
    ),
}
RESTART_TEXT = (
    "Restarted from the launcher: this conversation was resumed in a new session. "
    "The worktree, branch and files are as you left them. Carry on with the "
    "work from where you were."
)

# Delivery of the last Pause, from the input route's ``submit_state``.
DELIVERED = "delivered"
PENDING = "pending"
UNCONFIRMED = "unconfirmed"
FAILED = "failed"

# What the card shows for a remembered Pause.
STATE_SENT = "sent"
STATE_PAUSED = "paused"

# A pause older than this belongs to a session long gone; the store stays small.
MAX_AGE_S = 7 * 24 * 3600

# The transcript's clock and this process's agree to well within this, so a
# Pause line stamped this much before the recorded send is still this send.
TAKEN_SKEW_S = 5.0

# Two devices tapping at once must not overwrite each other's records.
_lock = threading.Lock()

Records = Dict[str, Dict[str, Any]]


def delivery_of(verdict: Mapping[str, Any]) -> str:
    """The delivery word for one input-route verdict.

    ``confirmed`` is delivered and ``pending`` is with the session-host's
    submit watcher. ``not_submitted`` (Enter never went in) is a failed send.
    ``unconfirmed`` (sent, nothing verified it) stays its own word, and so
    does a verdict with no ``submit_state`` unless it says ``delivered: true``.
    """
    submit_state = str(verdict.get("submit_state") or "")
    if submit_state == "confirmed":
        return DELIVERED
    # state-literal-exempt: the session-host's own submit verdict, translated here and never stored
    if submit_state == "pending":
        return PENDING
    if submit_state == "not_submitted":
        return FAILED
    if not submit_state and verdict.get("delivered") is True:
        return DELIVERED
    return UNCONFIRMED


def _clean(raw: object, now: float) -> Records:
    if not isinstance(raw, dict):
        return {}
    kept: Records = {}
    for sid, row in raw.items():
        if not isinstance(sid, str) or not isinstance(row, dict):
            continue
        sent_at = row.get("sent_at")
        if not isinstance(sent_at, (int, float)) or isinstance(sent_at, bool):
            continue
        if now - sent_at > MAX_AGE_S:
            continue
        delivery = row.get("delivery")
        if delivery not in (DELIVERED, PENDING, UNCONFIRMED, FAILED):
            continue
        kept[sid] = {
            "sent_at": float(sent_at),
            "delivery": delivery,
            "reason": str(row.get("reason") or ""),
        }
    return kept


def read_pauses(path: Optional[Path] = None, *, now: Optional[float] = None) -> Records:
    """Every remembered Pause; ``{}`` when nothing readable is on file."""
    target = Path(path or LANE_PAUSES_FILE)
    raw = read_json_or(target, {}, "lane pauses", expect=dict)
    return _clean(raw, time.time() if now is None else now)


def _write(target: Path, records: Records) -> None:
    runtime_files.make_dirs(target.parent)
    atomic_write_json(target, records)


def record_pause(
    sid: str, delivery: str, reason: str = "", *,
    path: Optional[Path] = None, now: Optional[float] = None,
) -> Dict[str, Any]:
    """Remember a Pause sent to ``sid`` and how its delivery went; the row written."""
    target = Path(path or LANE_PAUSES_FILE)
    moment = time.time() if now is None else now
    row = {"sent_at": moment, "delivery": delivery, "reason": reason}
    with _lock:
        records = read_pauses(target, now=moment)
        records[sid] = row
        _write(target, records)
    logger.info("ℹ️ lane pause for %s recorded: %s %s", sid[:8], delivery, reason)
    return row


def clear_pause(sid: str, *, path: Optional[Path] = None) -> bool:
    """Forget ``sid``'s Pause; whether there was one."""
    target = Path(path or LANE_PAUSES_FILE)
    with _lock:
        records = read_pauses(target)
        if records.pop(sid, None) is None:
            return False
        _write(target, records)
    logger.info("ℹ️ lane pause for %s cleared", sid[:8])
    return True


def pause_state(
    record: Mapping[str, Any], status: Optional[str], age_seconds: Optional[int], now: float,
    *, taken: bool = False,
) -> str:
    """What a card shows for one remembered Pause.

    A failed send shows ``failed``, and an unconfirmed one ``unconfirmed``
    until ``taken`` (the lane's transcript shows the Pause, see
    :func:`steer_taken`). A delivered, pending or taken one is ``paused``
    once the card's turn has ended at or after the send, judged by the card's
    status and the moment that status took hold (``now - age_seconds``);
    with either unknown it stays ``sent``.
    """
    delivery = record.get("delivery")
    if delivery == FAILED or (delivery == UNCONFIRMED and not taken):
        return str(delivery)
    entry = card_status.CARD_STATUSES.get(str(status or ""))
    if entry is None or not entry.turn_ended or age_seconds is None:
        return STATE_SENT
    return STATE_PAUSED if now - age_seconds >= float(record["sent_at"]) else STATE_SENT


def _user_text(obj: Mapping[str, Any]) -> str:
    """The text of one transcript ``user`` line, ``""`` for any other line."""
    if obj.get("type") != "user":
        return ""
    content = (obj.get("message") or {}).get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(
            str(block.get("text") or "") for block in content if isinstance(block, dict)
        )
    return ""


def steer_taken(transcript_path: Any, text: str, sent_at: float) -> bool:
    """Whether the lane's transcript shows it took ``text`` after ``sent_at``.

    The session host verifies only long payloads, so a short steer comes back
    ``unconfirmed`` even when the lane took it; the lane's own conversation
    is the evidence, as the chief's steer check treats an exchange that
    advanced past the send. Walking back from the newest line, the first of
    these decides: a user line holding ``text`` (taken when it is stamped at
    or after the send), or Claude Code's ``last-prompt`` entry (taken when it
    holds ``text``). The second matters because large request entries follow
    the user line, which can fall outside the bounded tail while the
    ``last-prompt`` entry, written after the turn, stays in it. An unreadable
    transcript is no evidence.
    """
    if not transcript_path:
        return False
    for obj in reversed(_ExchangeTail(transcript_path).objects()):
        if obj.get("type") == "last-prompt":
            return text in str(obj.get("lastPrompt") or "")
        if text not in _user_text(obj):
            continue
        stamp = parse_iso(obj.get("timestamp"))
        return stamp is not None and stamp.timestamp() >= sent_at - TAKEN_SKEW_S
    return False


def taken_pauses(
    cards: List[Dict[str, Any]], rows: Mapping[str, Mapping[str, Any]], records: Records,
) -> AbstractSet[str]:
    """The session ids whose unconfirmed Pause the lane's transcript shows it took.

    Only a card with an unconfirmed Pause pays for the bounded tail read.
    """
    taken = set()
    for card in cards:
        sid = str(card.get("session_id") or "")
        record = records.get(sid)
        if record is None or record.get("delivery") != UNCONFIRMED:
            continue
        row = rows.get(str(card.get("state_sid") or "")) or {}
        if steer_taken(row.get("transcript_path"), STEER_TEXT[PAUSE], float(record["sent_at"])):
            taken.add(sid)
    return taken


def annotate_board(
    cards: List[Dict[str, Any]], managed: Optional[AbstractSet[str]],
    rows: Mapping[str, Mapping[str, Any]],
) -> None:
    """The Board poll's one step: read the remembered Pauses, look for the
    evidence an unconfirmed one was taken, and :func:`annotate` the cards."""
    records = read_pauses()
    annotate(cards, managed, records, taken=taken_pauses(cards, rows, records))


def steer_refusal(card: Mapping[str, Any]) -> Optional[str]:
    """Why a session takes no structured steer, ``None`` when it does.

    The chief and a channel session keep their own controls; a detached
    session has no launcher terminal to steer or restart.
    """
    label = str(card.get("label") or "")
    if label == "chief":
        return "The chief is steered from its own chat"
    if label.startswith(CHANNEL_LABEL_PREFIX):
        return "A channel session is steered from its channel"
    if not card.get("alive", True):
        return "This session has ended"
    if card.get("kind") == "remote":
        return "Detached session: steer it from its own console on the PC"
    return None


def session_restart_refusal(card: Mapping[str, Any]) -> Optional[str]:
    """Why a session can't be quit and resumed in place, ``None`` when it can.

    A resume needs a conversation id the agent takes, and only Claude's is
    known here; every other agent stays hidden until its resume by id is
    probed. The ``card`` carries ``state_sid``, the conversation id.
    """
    refusal = steer_refusal(card)
    if refusal:
        return refusal
    if str(card.get("agent") or "claude").lower() != "claude":
        return "Restart resumes Claude conversations only"
    if not card.get("state_sid"):
        return "This session's conversation id is not known yet"
    return None


def restart_refusal(card: Mapping[str, Any], managed: Optional[AbstractSet[str]]) -> Optional[str]:
    """Why the Board drawer offers no Restart, ``None`` when it does.

    The drawer's Restart stays on a chief lane; the Code tab's menu offers it
    on any session :func:`session_restart_refusal` accepts.
    """
    refusal = steer_refusal(card)
    if refusal:
        return refusal
    if managed is None:
        return "The chief's lane list can't be read, so this may not be a lane"
    if str(card.get("session_id") or "") not in managed:
        return "Only a chief lane can be restarted"
    return session_restart_refusal(card)


def annotate(
    cards: List[Dict[str, Any]], managed: Optional[AbstractSet[str]], records: Records,
    *, taken: AbstractSet[str] = frozenset(), now: Optional[float] = None,
) -> None:
    """Stamp every session card with its ``steer`` block, in place.

    ``steer`` is ``None`` for a session that takes no structured steer (the
    chief, a channel session, an ended one). Otherwise: ``lane`` (true, false,
    or ``None`` when the lane list can't be read), ``disabled`` (why the
    buttons are off, a detached session), ``restart`` (why Restart is off, or
    ``None``) and ``pause`` (``None``, or the remembered Pause's ``state``,
    ``sent_at`` and ``reason``). ``taken`` holds the session ids whose
    unconfirmed Pause the transcript shows (:func:`taken_pauses`).
    """
    moment = time.time() if now is None else now
    for card in cards:
        refusal = steer_refusal(card)
        sid = str(card.get("session_id") or "")
        if not sid or (refusal and card.get("kind") != "remote"):
            card["steer"] = None
            continue
        record = records.get(sid)
        pause = None
        if record is not None:
            pause = {
                "state": pause_state(
                    record, card.get("status"), card.get("age_seconds"), moment, taken=sid in taken),
                "sent_at": record["sent_at"],
                "reason": record.get("reason") or "",
            }
        card["steer"] = {
            "lane": None if managed is None else sid in managed,
            "disabled": refusal,
            "restart": restart_refusal(card, managed),
            "pause": pause,
        }

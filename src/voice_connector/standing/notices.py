"""Proactive updates for a voice session: what happened since the owner last
heard, held until the assistant's next call.

The watcher reads the launcher's session list, the Board and (for the
``message`` kind) the chief's plan, the same routes the read tools use, and
compares each read with the last. Only three kinds of change become a notice,
each only while the owner switched it on (``voice_connector.notify``):

* ``turn_ended``: a session that was working finished its turn, or ended.
* ``message``: a session or the chief asks the owner a new question, or a new
  owner check waits.
* ``action``: a lane waits for the owner's yes before it acts, on a
  permission prompt or a plan.

Nothing else reaches the queue: the watcher reads no transcript and no status
step, so tool calls and intermediate steps have no way in, and
:meth:`NoticeQueue.add` refuses any other kind.

No vendor's voice mode is known to speak a message the server sends on its
own, so delivery is the same on every vendor path: the server hands the
pending notices to whichever vendor calls next (``get_updates``, or any
tool's reply), once (docs/interaction/voice-connector.md, "Proactive updates").
"""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, FrozenSet, List, Optional

from src.board.cards import card_status
from src.voice_connector.answers import VoiceToolError, clip, read
from src.voice_connector.launcher import Fetch
from src.voice_connector.standing.config import NOTIFY_KINDS
from src.voice_connector.tooling.sessions import (
    BOARD,
    CHIEF_PLAN,
    Session,
    cards_by_session,
    live_sessions,
    open_chief_questions,
    question_key,
    waiting_owner_checks,
)

logger = logging.getLogger(__name__)

#: Held notices at most: a backlog past this is spoken as its newest ten.
CAP = 10
#: A notice older than this is dropped unheard: "just finished" goes stale.
TTL_S = 30 * 60
#: How often the watcher reads the launcher: two light reads, and a turn that
#: ended is still news a quarter of a minute later.
POLL_S = 15.0
_TEXT_CAP = 200

#: A turn counts as finished when a working session reaches one of these. A
#: pending tool, a decision picker and a stall are not finished turns: the
#: last two are the ``action`` and ``message`` kinds' business.
FINISHED: FrozenSet[str] = frozenset({
    card_status.IDLE, card_status.IDLE_FINISHED, card_status.AWAITING_INPUT, card_status.WAITING_ON_TASK,
})
#: A session card's ``decision`` that is a lane about to act on the owner's yes.
ACTION_DECISIONS = {"permission": "waits for your yes to run a tool", "plan": "has a plan waiting for your approval"}


@dataclass(frozen=True)
class Notice:
    kind: str
    text: str
    at: float


class NoticeQueue:
    """The notices not yet spoken, shared by every vendor's server; a notice
    is handed out once, to whichever vendor calls first."""

    def __init__(self, *, cap: int = CAP, ttl_s: float = TTL_S,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self._cap = cap
        self._ttl_s = ttl_s
        self._clock = clock
        self._items: List[Notice] = []
        # The watcher adds from a worker thread while a tool takes on the loop.
        self._lock = threading.Lock()

    def add(self, kind: str, text: str) -> None:
        if kind not in NOTIFY_KINDS:
            raise ValueError(f"no notice kind {kind!r}")
        with self._lock:
            self._items.append(Notice(kind=kind, text=clip(text, _TEXT_CAP), at=self._clock()))
            del self._items[:-self._cap]

    def take(self) -> List[Dict[str, str]]:
        """Every fresh notice, oldest first, and none left behind."""
        with self._lock:
            now = self._clock()
            fresh = [n for n in self._items if now - n.at <= self._ttl_s]
            self._items = []
        return [{"kind": n.kind, "text": n.text} for n in fresh]

    def __len__(self) -> int:
        with self._lock:
            return len(self._items)


@dataclass
class _Snapshot:
    """One read of what the watcher compares: each session's status and name,
    and the keys of every question, owner check and pending action."""

    status: Dict[str, str] = field(default_factory=dict)
    names: Dict[str, str] = field(default_factory=dict)
    messages: Dict[str, str] = field(default_factory=dict)
    actions: Dict[str, str] = field(default_factory=dict)


def _needs(card: Dict[str, Any]) -> str:
    summary = card.get("summary") or {}
    return clip(summary.get("needs") or summary.get("text") or "", 160) if isinstance(summary, dict) else ""


def _said(head: str, detail: str) -> str:
    return f"{head}: {detail}" if detail else f"{head}."


class Watcher:
    """Reads the launcher once a pass and queues a notice for each switched-on
    kind of change. The first pass only learns what is there."""

    def __init__(self, fetch: Fetch, queue: NoticeQueue, kinds: FrozenSet[str]) -> None:
        self._fetch = fetch
        self._queue = queue
        self._kinds = frozenset(kinds) & frozenset(NOTIFY_KINDS)
        self._last: Optional[_Snapshot] = None

    @property
    def active(self) -> bool:
        return bool(self._kinds)

    def _read(self) -> _Snapshot:
        sessions, _stale = live_sessions(self._fetch)
        board = read(self._fetch, BOARD)
        cards = cards_by_session(board)
        snap = _Snapshot()
        for s in sessions:
            card = cards.get(s.session_id) or {}
            status = str(card.get("status") or s.row.get("board_status") or card_status.UNKNOWN)
            snap.status[s.session_id] = status
            snap.names[s.session_id] = "The chief" if s.is_chief else s.name
            self._prompts(snap, s, card, status)
        if "message" in self._kinds:
            for item in waiting_owner_checks(board):
                ref = str(item.get("ref"))
                snap.messages[f"check:{ref}"] = _said(f"An owner check waits: {ref}", clip(item.get("title") or "", 120))
            for index, item in open_chief_questions(read(self._fetch, CHIEF_PLAN)):
                snap.messages[f"chief:{question_key(item, index)}"] = _said(
                    "The chief asks", clip(item.get("question") or item.get("text"), 160))
        return snap

    @staticmethod
    def _prompts(snap: _Snapshot, s: Session, card: Dict[str, Any], status: str) -> None:
        if status not in card_status.NEEDS_HUMAN:
            return
        name = "The chief" if s.is_chief else s.name
        decision = card.get("decision")
        if decision == "question":
            snap.messages[f"question:{s.session_id}"] = _said(f"{name} asks you", _needs(card))
        elif decision in ACTION_DECISIONS:
            snap.actions[f"{decision}:{s.session_id}"] = _said(f"{name} {ACTION_DECISIONS[decision]}", _needs(card))

    def poll(self) -> int:
        """One pass; how many notices it queued. A failed read queues nothing
        and keeps the last snapshot, so a launcher restart is not every
        session ending."""
        if not self._kinds:
            return 0
        try:
            snap = self._read()
        except VoiceToolError as exc:
            logger.info(f"ℹ️ voice connector notices: launcher not read this pass: {exc}")
            return 0
        last, self._last = self._last, snap
        if last is None:
            return 0
        found = []
        if "turn_ended" in self._kinds:
            for sid, before in last.status.items():
                if sid not in snap.status:
                    found.append(("turn_ended", f"{last.names[sid]} ended."))
                elif before == card_status.WORKING and snap.status[sid] in FINISHED:
                    found.append(("turn_ended", f"{snap.names[sid]} finished its turn."))
        for kind, now, before in (("message", snap.messages, last.messages), ("action", snap.actions, last.actions)):
            if kind in self._kinds:
                found.extend((kind, text) for key, text in now.items() if key not in before)
        for kind, text in found:
            self._queue.add(kind, text)
        if found:
            logger.info(f"ℹ️ voice connector notices: {len(found)} queued "
                        f"({', '.join(sorted({k for k, _t in found}))})")
        return len(found)

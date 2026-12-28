"""Whether a Life OS conversation has a live launcher session, and what it is doing.

The conversation list draws one mark per row from :class:`LiveState`. The
sessions attached to each conversation come from
:func:`src.life_os.delete.group_by_conversation`, the same map Delete and Resume
consult, and what each one is doing is its Board card status, so the Life tab
and the Board never disagree about a session.
"""

from __future__ import annotations

import logging
from enum import StrEnum
from pathlib import Path
from typing import Any, Dict, List, Optional

from src import board
from src.board.cards import card_status
from src.life_os.delete import stoppable_sessions
from src.webapp_config import WebappConfig

logger = logging.getLogger(__name__)


class LiveState(StrEnum):
    """The mark on one conversation row."""

    #: A live session is attached and working.
    RUNNING = "running"
    #: A live session is attached and its turn is over: it waits for the owner.
    WAITING = "waiting"
    #: No live session is attached.
    NONE = "none"
    #: It could not be established. Never drawn as :attr:`NONE`.
    UNKNOWN = "unknown"


# A session waiting on its own background task, or on an ordinary tool call, is
# not waiting for the owner.
_WORKING = frozenset({
    card_status.WORKING, card_status.WAITING_ON_TASK, card_status.TOOL_PENDING,
})


def conversation_id(skill_id: str, filename: str) -> str:
    """The stable name of one conversation: ``<skill>/<capture file>``."""
    return f"{skill_id}/{filename}"


def state_of(statuses: List[Optional[str]]) -> LiveState:
    """One conversation's state from its attached sessions' card statuses.

    A working session outranks one whose status is not known, which outranks
    a resting one.
    """
    if not statuses:
        return LiveState.NONE
    if any(status in _WORKING for status in statuses):
        return LiveState.RUNNING
    if any(status not in card_status.CARD_STATUSES or status == card_status.UNKNOWN
           for status in statuses):
        return LiveState.UNKNOWN
    return LiveState.WAITING


def mark_live(
    cfg: WebappConfig, rows: List[Dict[str, Any]],
    sessions: Optional[List[Dict[str, Any]]], groups: Dict[str, List[Dict[str, Any]]],
) -> None:
    """Set ``live`` on every row, from one already-made session-host read.

    A ``running`` row also gets ``live_sessions``, the ids Stop may end
    (:func:`src.life_os.delete.stoppable_sessions`).

    ``sessions`` is ``None`` when the host could not be asked: every row is then
    ``unknown``. The card statuses are read only when some row has a session
    attached. Blocking file IO: callers run it on a named pool.
    """
    if sessions is None:
        for row in rows:
            row["live"] = LiveState.UNKNOWN.value
        return
    owners = [groups.get(str(row["sid"]).lower(), []) if row.get("sid") else [] for row in rows]
    statuses: Dict[str, str] = {}
    if any(owners):
        try:
            state = board.read_sessions_state(Path(cfg.sessions_state_file))
            statuses = {str(card.get("session_id")): str(card.get("status"))
                        for card in board.merge_sessions(sessions, state["rows"])
                        if card.get("session_id")}
        except (OSError, ValueError) as exc:
            logger.warning("⚠️ Life OS list: the live sessions' status is not readable (%s)", exc)
    stoppable: Dict[str, List[str]] = {}
    if any(owners):
        try:
            stoppable = stoppable_sessions(cfg, sessions, groups)
        except (OSError, ValueError) as exc:
            logger.warning("⚠️ Life OS list: no session can be offered to stop (%s)", exc)
    for row, attached in zip(rows, owners):
        live = state_of([statuses.get(str(s.get("session_id"))) for s in attached])
        row["live"] = live.value
        if live is LiveState.RUNNING:
            row["live_sessions"] = stoppable.get(str(row["sid"]).lower(), [])

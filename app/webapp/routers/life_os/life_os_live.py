"""Which Life OS conversations a running launcher session is attached to.

The one place the Life OS routers ask the session host about conversations:
Resume and Delete need to know whether one is open, the list and the search
mark each row with it and set the Telegram bot chats apart. No routes.
"""

from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional

from app.webapp.route_pools import LIFE_OS_FILES, SESSION_HOST, run_on
from src.clients import session as session_client
from src.life_os.bot_titles import (
    apply_bot_titles,
    bot_conversation_ids,
    split_system_rows,
)
from src.life_os.delete import group_by_conversation
from src.life_os.live_state import mark_live as mark_live_rows
from src.webapp_config import WebappConfig

logger = logging.getLogger(__name__)


async def split_system_chats(
    cfg: WebappConfig, conversations: List[Dict[str, Any]], *, title: bool = False,
    mark_live: bool = False,
) -> tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """``(normal, system)``: the Telegram bot chats apart from the owner's own.

    A bot chat is one a live ``telegram:*`` session holds, whose capture shows
    channel turns, or that carries the fixed bot title (``bot_rule``); the last
    two outlive the session, so a restarted bot's old conversation stays
    system, unless the owner has since renamed it (their title wins). Nothing is
    deleted or relabelled: the rows only land in the second list. ``title`` also
    gives an untitled live bot row its fixed title, and ``mark_live`` sets each
    row's ``live`` state from the same host read.

    When the session host cannot be asked, the live marker is unknown, not
    absent: the other two still classify, and a chat only a live label marks
    stays in the normal list for that one read.
    """
    sessions: Optional[List[Dict[str, Any]]] = None
    groups: Dict[str, List[Dict[str, Any]]] = {}
    try:
        listed = await run_on(SESSION_HOST, session_client.list_sessions, cfg.session_host_port)
        groups = await _group_by_conversation(cfg, listed)
        sessions = listed
    except (session_client.SessionHostError, OSError, ValueError) as exc:
        logger.info("ℹ️ Life OS conversations read without live sessions: %s", exc)
    bots = bot_conversation_ids(groups)
    if mark_live:
        await run_on(LIFE_OS_FILES, mark_live_rows, cfg, conversations, sessions, groups)
    if title and any(not c["title"] and c["sid"] and c["path"] for c in conversations):
        await run_on(LIFE_OS_FILES, apply_bot_titles, cfg, conversations, bots)
    return split_system_rows(conversations, bots)


async def _conversation_sessions(cfg: WebappConfig) -> Dict[str, List[Dict[str, Any]]]:
    """Claude conversation ids a running launcher session is attached to, each to its sessions.

    Two independent signals, either of which makes a conversation live: the
    id a session was *launched* to resume (``--resume <id>`` in its flags, what
    Life OS's Resume spawns), and the id the Board's claim walk assigns it from
    the hook state row (a session that moved to another conversation via
    ``/resume`` or ``/clear``). Raises ``SessionHostError`` when the host
    cannot be asked: that is "unknown", and the caller must not read it as
    "nothing is running".
    """
    sessions = await run_on(SESSION_HOST, session_client.list_sessions, cfg.session_host_port)
    return await _group_by_conversation(cfg, sessions)


async def _group_by_conversation(
    cfg: WebappConfig, sessions: List[Dict[str, Any]],
) -> Dict[str, List[Dict[str, Any]]]:
    """:func:`_conversation_sessions` over a session list the caller already has.

    The grouping itself is ``src.life_os.delete.group_by_conversation`` (shared
    with the zombie cleanup job); it reads the hook-state file, so it
    runs off the loop.
    """
    return await run_on(LIFE_OS_FILES, group_by_conversation, cfg, sessions)


async def _live_conversations(cfg: WebappConfig) -> Dict[str, Dict[str, Any]]:
    """:func:`_conversation_sessions` with one session per conversation (the last seen)."""
    return {sid: owners[-1] for sid, owners in (await _conversation_sessions(cfg)).items()}

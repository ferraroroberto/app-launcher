"""The sessions running in the Life OS checkout, for the tab's Live now group.

    GET /api/life-os/live → {"available": bool, "sessions": [...]}  (token)

Read from the session host, not from the conversation index, so a session
shows before Life OS has recorded its conversation. It returns what the
sessions list already does (names, no transcript content) plus the
conversation ids each session is on, so the tab never lists one twice.
``available: false`` means the host could not be asked, never "nothing runs".

Mounted on ``life_os.router`` via ``include_router``.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Dict, List

from fastapi import APIRouter, Request

from app.webapp.route_pools import LIFE_OS_FILES, SESSION_HOST, run_on
from app.webapp.routers.life_os.life_os_live import conversation_groups
from app.webapp.routers.life_os.life_os_names import is_life_os_session
from src import board
from src.clients import session as session_client
from src.life_os.live_state import state_of
from src.webapp_config import WebappConfig

logger = logging.getLogger(__name__)
router = APIRouter()

# What a row needs to be named (sessions.js's sessionTitle) and opened.
_CARD_KEYS = (
    "session_id", "kind", "agent", "label", "name", "model", "project_dir",
    "started_at", "manual_title", "live_title", "prompt_title",
    "shared_name", "shared_name_source",
)


def _cards(cfg: WebappConfig, sessions: List[Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
    """Board cards by session id, so the tab and the Board never disagree."""
    try:
        state = board.read_sessions_state(Path(cfg.sessions_state_file))
        cards = board.merge_sessions(sessions, state["rows"])
    except (OSError, ValueError) as exc:
        logger.warning("⚠️ Life OS live list: the sessions' status is not readable (%s)", exc)
        return {}
    return {str(c.get("session_id")): c for c in cards if c.get("session_id")}


@router.get("/api/life-os/live")
async def live_now(request: Request) -> Dict[str, Any]:
    cfg: WebappConfig = request.app.state.webapp_config
    try:
        sessions = await run_on(SESSION_HOST, session_client.list_sessions, cfg.session_host_port)
    except session_client.SessionHostError as exc:
        logger.info("ℹ️ Life OS live list: session host unavailable (%s)", exc)
        return {"available": False, "sessions": []}
    # A Telegram bot's session is the channel's, not one the owner started here.
    mine = [s for s in sessions
            if s.get("alive", True) and is_life_os_session(cfg, s)
            and not str(s.get("label") or "").startswith("telegram:")]
    if not mine:
        return {"available": True, "sessions": []}
    try:
        groups = await conversation_groups(cfg, sessions)
    except (OSError, ValueError) as exc:
        logger.warning("⚠️ Life OS live list: conversations not matched (%s)", exc)
        groups = {}
    # Merged over every session: the claim walk needs the whole set.
    cards = await run_on(LIFE_OS_FILES, _cards, cfg, sessions)
    rows = []
    for session in mine:
        session_id = str(session.get("session_id"))
        card = cards.get(session_id) or {}
        rows.append({
            **{key: card.get(key, session.get(key)) for key in _CARD_KEYS},
            "state": state_of([card.get("status")]).value,
            "age_seconds": card.get("age_seconds"),
            "conversations": sorted(
                sid for sid, owners in groups.items()
                if any(str(o.get("session_id")) == session_id for o in owners)),
        })
    rows.sort(key=lambda r: str(r.get("started_at") or ""), reverse=True)
    return {"available": True, "sessions": rows}

"""The ``#resume/<conversation-id>`` deep link's server half.

Another fleet app links to a Claude conversation by its id alone. The page
asks ``GET /api/claude-code/resolve-conversation/{id}`` once: which Coding
project the conversation belongs to, and which live session, if any, already
runs it. A live one is opened as it is; only a conversation with no live
session is launched (``POST /api/apps/{app_id}/launch`` with ``resume_id``),
and that launch re-checks under :func:`conversation_launch_lock` so two clicks
never start two sessions on one conversation.

Passkey-gated like every session open (``src.middleware.routes``): the answer
names a live session and a project, and the link itself carries no token.
"""

from __future__ import annotations

import asyncio
import logging
import time
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

from fastapi import APIRouter, HTTPException, Query, Request

from app.webapp.route_pools import SESSION_FILES, run_on
from app.webapp.routers.board.board_spawn import read_live_sessions
from app.webapp.routers.sessions.session_transcript import history_path
from src import board
from src.registry import AppEntry, live_claude_code_entries
from src.session_view.conversation import conversation_link
from src.session_view.files.directory_names import same_directory
from src.session_view.reading.transcript_locate import claude_resume_id
from src.session_view.screen import resume_picker
from src.webapp_config import WebappConfig

logger = logging.getLogger(__name__)

router = APIRouter()

# One lock per conversation id, held from the live check to the spawn, so two
# launches of one conversation run one after the other and the second finds
# the first's session. Ids are few and the locks tiny, so none is evicted.
_LAUNCH_LOCKS: Dict[str, asyncio.Lock] = {}


def conversation_launch_lock(conversation_id: str) -> asyncio.Lock:
    """The lock that serializes launches of ``conversation_id``."""
    return _LAUNCH_LOCKS.setdefault(conversation_id, asyncio.Lock())


def _ms(since: float) -> int:
    return round((time.perf_counter() - since) * 1000)


def _match_live(
    conversation_id: str, dirs: List[str], live: List[Dict[str, Any]], rows: Dict[str, Any]
) -> Tuple[Optional[Dict[str, Any]], bool]:
    """``(session, busy)``: the alive Claude session whose conversation is
    ``conversation_id``, and whether a running Claude process holds it when
    no session can be named.

    Only sessions in one of ``dirs`` (the folder the conversation ran in and
    its project's) are read, since a conversation lives in its folder. A
    session is on the conversation when its history file names it (the hook
    row, else the filesystem correlation) or its ``--resume <id>`` launch
    flags do: before a resumed session writes, the folder scan can name
    another recent file, and a second session is the worse mistake. A
    session neither can name (a
    folder shared by several sessions with no hook row) is found through
    Claude Code's process registry, paired by start time; one it cannot pair
    leaves the conversation ``busy``, which a launch refuses.
    """
    claude = [
        s for s in live
        if s.get("alive") and str(s.get("agent") or "claude").lower() == "claude"
        and (not dirs or any(same_directory(s.get("project_dir"), d) for d in dirs))
    ]
    for session in claude:
        if claude_resume_id(session) == conversation_id:
            return session, False
        path, _flavor, _why = history_path(session, rows, live)
        if path is not None and path.stem.lower() == conversation_id:
            return session, False
    registry = conversation_link.running_registry()
    holders = conversation_link.registry_holders(conversation_id, dirs, registry)
    for holder in holders:
        paired = conversation_link.pair_with_session(holder, registry, claude)
        if paired is not None:
            return paired, False
    return None, bool(holders)


def _read_live(
    cfg: WebappConfig,
) -> Tuple[List[Dict[str, Any]], Optional[str], Dict[str, Any]]:
    live, error = read_live_sessions(cfg.session_host_port)
    state = board.read_sessions_state(Path(cfg.sessions_state_file))
    return live, error, state["rows"]


async def live_session_on(
    cfg: WebappConfig, conversation_id: str, dirs: Iterable[str]
) -> Tuple[Optional[Dict[str, Any]], bool]:
    """``(session, busy)`` for ``conversation_id``, as :func:`_match_live`
    answers it.

    503 when the session-host's list can't be read: whether a session runs the
    conversation is then unknown, and a launch would risk a second one.
    """
    live, error, rows = await run_on(SESSION_FILES, _read_live, cfg)
    if error:
        raise HTTPException(
            status_code=503,
            detail="The session list can't be read right now, so it is unknown "
                   "whether that conversation is already open: try again in a moment",
        )
    wanted = [d for d in dirs if d]
    return await run_on(SESSION_FILES, _match_live, conversation_id, wanted, live, rows)


def _entries(cfg: WebappConfig) -> List[AppEntry]:
    return live_claude_code_entries(Path(cfg.projects_dir), list(cfg.projects_ignore))


@router.get("/api/claude-code/resolve-conversation/{conversation_id}")
async def resolve_conversation(
    conversation_id: str, request: Request, project: str = Query(default="")
) -> Dict[str, Any]:
    """Where a Claude conversation is on this PC, for the ``#resume/<id>`` link.

    ``project`` is an optional Coding project id that makes the lookup one
    folder's ``stat`` instead of a scan. Answers ``{conversation_id, app_id,
    name, live_sid, session, busy, resumable, timing_ms}``: ``live_sid``/``session``
    name the live session already on it (``None`` for none), ``busy`` says a
    running Claude process holds it but no session could be named (never
    launch then), ``resumable`` that a launch can resume it, ``app_id`` the
    project a launch would use (``None`` when the folder it ran in is not a
    Coding project). 400 for a malformed id, 404 when no project folder holds
    it, 503 when the projects folder or the session list can't be read.
    """
    cfg: WebappConfig = request.app.state.webapp_config
    started = time.perf_counter()
    cid = conversation_link.normalize_id(conversation_id)
    if cid is None:
        raise HTTPException(status_code=400, detail="Not a Claude conversation id")
    entries = await run_on(SESSION_FILES, _entries, cfg)
    try:
        located = await run_on(SESSION_FILES, conversation_link.locate, cid, entries, project)
    except OSError as exc:
        logger.warning("⚠️ resolve-conversation %s: projects folder unreadable: %s", cid[:8], exc)
        raise HTTPException(status_code=503, detail="Claude's projects folder can't be read") from exc
    located_ms = _ms(started)
    if located is None:
        logger.info("ℹ️ resolve-conversation %s: not on this PC (%d ms)", cid[:8], located_ms)
        raise HTTPException(status_code=404, detail=f"This PC has no conversation {cid}")
    entry = located.entry
    session, busy = await live_session_on(cfg, cid, [located.cwd, str(entry.project_dir) if entry else ""])
    resumable = session is None and not busy and entry is not None and await run_on(
        SESSION_FILES, _resumable, str(entry.project_dir), cid
    )
    total_ms = _ms(started)
    logger.info(
        "ℹ️ resolve-conversation %s: project=%s live=%s busy=%s resumable=%s (located %d ms, total %d ms)",
        cid[:8], entry.id if entry else "-", str(session.get("session_id"))[:8] if session else "-",
        busy, resumable, located_ms, total_ms,
    )
    return {
        "conversation_id": cid,
        "app_id": entry.id if entry else None,
        "name": entry.name if entry else None,
        "live_sid": str(session.get("session_id")) if session else None,
        "session": session,
        "busy": busy,
        "resumable": bool(resumable),
        "timing_ms": {"located": located_ms, "total": total_ms},
    }


def _resumable(project_dir: str, conversation_id: str) -> bool:
    try:
        resume_picker.offered_session(project_dir, conversation_id)
    except (ValueError, resume_picker.ResumeRefused):
        return False
    return True

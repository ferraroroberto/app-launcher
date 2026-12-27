"""A name given to a live session before its conversation is recorded.

The rename route keeps such a name (:func:`remember_session_name`); while any
is waiting, :func:`tick_forever` finds which conversation its session is on
and, once Life OS has recorded it, writes the name as the conversation's title.
It runs after the session has ended too, since a capture can be written last.
No routes.
"""

from __future__ import annotations

import asyncio
import logging
import os
import subprocess
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

from app.webapp.route_pools import LIFE_OS_FILES, SESSION_HOST, run_on
from app.webapp.routers.life_os import life_os_conversations
from app.webapp.routers.life_os.life_os_live import conversation_groups
from src import board
from src.clients import session as session_client
from src.life_os import pending_names
from src.life_os.layout import LifeOsLayout
from src.life_os.title_sync import TitleSync
from src.webapp_config import WebappConfig

logger = logging.getLogger(__name__)

TICK_SECONDS = 5.0
# A dead session no conversation was ever seen for: its hook row may still land.
_UNSEEN_GRACE_SECONDS = 3600
# What the last search that found no capture looked at, per session: the
# captures are only read again once an index or the session's ids change.
_searched: Dict[str, Tuple[Any, ...]] = {}


def is_life_os_session(cfg: WebappConfig, session: Dict[str, Any]) -> bool:
    """Whether a session was started in the Life OS checkout."""
    folder = str(session.get("project_dir") or "")
    if not folder or not cfg.life_os_dir:
        return False
    return os.path.normcase(os.path.normpath(folder)) == os.path.normcase(
        os.path.normpath(cfg.life_os_dir))


async def remember_session_name(
    cfg: WebappConfig, sessions: List[Dict[str, Any]], session_id: str, title: str,
    sync: Optional[Dict[str, Any]],
) -> None:
    """After a session rename: keep the name if no conversation took it.

    ``sync`` is :func:`life_os_conversations.sync_session_title`'s verdict.
    A cleared name, or one a conversation already has, drops what was waiting.
    """
    session = next((s for s in sessions if str(s.get("session_id")) == session_id), None)
    unsaved = sync is None or sync.get("status") == TitleSync.FAILED
    if title and unsaved and session and is_life_os_session(cfg, session):
        await run_on(LIFE_OS_FILES, pending_names.remember, session_id, " ".join(title.split()))
    else:
        await run_on(LIFE_OS_FILES, pending_names.forget, session_id)


def _index_signature(cfg: WebappConfig) -> Tuple[Any, ...]:
    stamps = []
    for skill in LifeOsLayout.from_config(cfg).skills():
        index = life_os_conversations._safe_conversation_index(skill)
        try:
            stamps.append((str(index), index.stat().st_mtime_ns) if index else None)
        except OSError:
            stamps.append(None)
    return tuple(stamps)


def _hook_conversations(cfg: WebappConfig) -> Dict[str, Set[str]]:
    """Conversation ids by launcher session id from the hook state, ended rows included."""
    state = board.read_sessions_state(Path(cfg.sessions_state_file))
    found: Dict[str, Set[str]] = {}
    for rows in (state["rows"], state["ended_rows"]):
        for sid, row in rows.items():
            owner = str(row.get("launcher_session_id") or "")
            if owner:
                found.setdefault(owner, set()).add(sid.lower())
    return found


async def apply_pending_names(cfg: WebappConfig) -> None:
    """One pass over the waiting names. Never drops one it could not write."""
    entries = await run_on(LIFE_OS_FILES, pending_names.read)
    if not entries or not cfg.life_os_dir:
        return
    sessions: Optional[List[Dict[str, Any]]] = None
    seen: Dict[str, Set[str]] = await run_on(LIFE_OS_FILES, _hook_conversations, cfg)
    try:
        sessions = await run_on(SESSION_HOST, session_client.list_sessions, cfg.session_host_port)
        for sid, owners in (await conversation_groups(cfg, sessions)).items():
            for owner in owners:
                # What the host says the session is on now outranks its history.
                seen.setdefault(str(owner.get("session_id")), set()).add(sid)
    except (session_client.SessionHostError, OSError, ValueError) as exc:
        logger.debug("Life OS pending names: live sessions not read (%s)", exc)
    signature = await run_on(LIFE_OS_FILES, _index_signature, cfg)
    for session_id, entry in entries.items():
        await _apply_one(cfg, session_id, entry, seen.get(session_id, set()), sessions, signature)


async def _apply_one(
    cfg: WebappConfig, session_id: str, entry: Dict[str, Any], seen: Set[str],
    sessions: Optional[List[Dict[str, Any]]], signature: Tuple[Any, ...],
) -> None:
    age = time.time() - float(entry.get("at") or 0)
    known = set(entry.get("sids") or [])
    sids = known | seen
    # An unreadable host does not make a session dead.
    alive = sessions is None or any(str(s.get("session_id")) == session_id for s in sessions)
    if age > pending_names.MAX_AGE_SECONDS or (
            not sids and not alive and age > _UNSEEN_GRACE_SECONDS):
        logger.info("ℹ️ Life OS pending name dropped: its conversation was never recorded")
        await run_on(LIFE_OS_FILES, pending_names.forget, session_id)
        return
    if sids != known:
        await run_on(LIFE_OS_FILES, pending_names.note_conversations, session_id, sids)
    if not sids:
        return
    looked = (entry["title"], tuple(sorted(sids)), signature)
    if _searched.get(session_id) == looked:
        return
    try:
        found = await run_on(
            LIFE_OS_FILES, life_os_conversations._captures_with_sessions, cfg, sids)
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        logger.warning("⚠️ Life OS pending name: captures not read (%s)", exc)
        return
    if not found:
        _searched[session_id] = looked
        return
    written = [await life_os_conversations.title_from_session(
        cfg, skill, path, entry["title"], "pending-name") for skill, path in found]
    if all(written):
        logger.info("ℹ️ Life OS conversation titled from a name given before it was recorded")
        _searched.pop(session_id, None)
        await run_on(LIFE_OS_FILES, pending_names.forget, session_id, title=entry["title"])


async def tick_forever(app: Any) -> None:
    """The canonical loop: with nothing waiting a beat costs one file read."""
    while True:
        try:
            cfg = getattr(app.state, "webapp_config", None)
            if cfg is not None:
                await apply_pending_names(cfg)
        except Exception:  # noqa: BLE001 — one bad beat must not end the timer
            logger.exception("❌ Life OS pending-name beat failed")
        await asyncio.sleep(TICK_SECONDS)

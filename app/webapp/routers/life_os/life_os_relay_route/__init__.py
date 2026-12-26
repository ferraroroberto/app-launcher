"""The general bot's cross-skill route: which session a chat's message goes to.

    POST <a profile's relay prefix>/route  {"chat", "skill", "query"}

Identity, scope and every action are the relay's own
(:mod:`app.webapp.routers.life_os.life_os_relay`); this only picks the thread, and sends
nothing. Only a profile with a ``cross_skill`` allow-list gets past the first
check. The chat's threads are in :mod:`src.life_os.relay_registry`.
"""

from __future__ import annotations

import logging
import time
from typing import Any, Dict, Optional

from fastapi import APIRouter, HTTPException, Request

from app.webapp.relay_scope import record_thread
from app.webapp.route_pools import LIFE_OS_FILES, run_on
from app.webapp.routers._helpers import maybe_json
from app.webapp.routers.life_os import life_os_relay as relay
from app.webapp.routers.life_os.life_os_conversations import skill_conversations
from app.webapp.routers.life_os.life_os_live import conversation_groups
from app.webapp.routers.life_os.life_os_search import _MAX_QUERY_CHARS
from src.life_os import relay_registry
from src.life_os.relay_state import RelayState

logger = logging.getLogger(__name__)
router = APIRouter()

# The deepest search tier (0 title, 1 topic) a conversation is reopened on: a
# deeper hit matches a detail the title does not show, and a wrong thread is
# worse than a new one.
_MAX_TIER = 1
_SEARCH_LIMIT = 10


class _SearchUnavailable(Exception):
    """The search could not run; the message says why."""


@router.post(f"{relay._PREFIX}/route")
async def relay_route(profile_id: str, request: Request) -> Dict[str, Any]:
    """The session a chat's message goes to: ``already_open``, ``opened``,
    ``resumed``, ``started``, or ``none``.

    With ``skill`` (an allow-listed one, named by the bot) it is the chat's thread
    with that skill while its session runs, else the best title or topic match for
    ``query`` among that skill's conversations, else a new one. Without it, it is
    the chat's current thread, reopened when its session has ended; ``none`` when
    there is none, so the bot asks which skill. Naming another skill is how a wrong
    route is put right: the first thread is neither written to nor closed. A search
    that could not run is ``unavailable``, never read as "no such conversation".
    """
    caller = await relay._caller(profile_id, request)
    body = await maybe_json(request)
    chat = relay._chat(body.get("chat"))
    if not caller.profile.cross_skill:
        relay._refuse(403, RelayState.NOT_THIS_SKILL,
                      f"{caller.profile.label} has no other skill to route to.")
    if not chat:
        relay._refuse(400, RelayState.REFUSED, "A route needs the chat's key.")
    if not body.get("skill"):
        return await _follow_up(caller, request, chat)
    query = str(body.get("query") or "").strip()
    if not query or len(query) > _MAX_QUERY_CHARS:
        relay._refuse(400, RelayState.REFUSED, "Name the topic in a few words (the query).")
    caller = relay._scoped(caller, body["skill"])
    thread = await run_on(
        LIFE_OS_FILES, relay_registry.thread, caller.profile.id, chat, caller.skill.id)
    current = await _running(caller, request, chat, thread)
    if current is not None:
        return current
    try:
        row = await _best_match(caller, query)
    except _SearchUnavailable as exc:
        return {"state": RelayState.UNAVAILABLE, "reason": str(exc)}
    if row is not None:
        return await relay._resume_row(caller, request, chat, row, "route")
    return await relay._start_new(caller, request, chat)


async def _follow_up(caller: relay._Caller, request: Request, chat: str) -> Dict[str, Any]:
    """The chat's current thread, reopened when its session has ended."""
    thread = await run_on(LIFE_OS_FILES, relay_registry.thread, caller.profile.id, chat)
    if thread is None:
        return {"state": RelayState.NONE,
                "message": "This chat has no thread yet; name the skill."}
    caller = relay._scoped(caller, thread.get("skill"))
    current = await _running(caller, request, chat, thread)
    if current is not None:
        return current
    path = str(thread.get("conversation") or "")
    rows = await skill_conversations(caller.cfg, caller.skill)
    row = next((r for r in rows if path and r["path"] == path), None)
    if row is None:
        return {"state": RelayState.NONE, "message": "This chat's last thread has ended and "
                                                     "can't be found; name the skill."}
    groups = await conversation_groups(caller.cfg, caller.sessions)
    if not (row["resumable"] and relay._offerable([row], groups)):
        relay._refuse(409, RelayState.NOT_RESUMABLE,
                      row["resume_reason"] or "That conversation can't be resumed.")
    return await relay._resume_row(caller, request, chat, row, "route")


async def _running(caller: relay._Caller, request: Request, chat: str,
                   thread: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """The ``already_open`` reply while the thread's session still runs on a
    conversation of the thread's skill, ``None`` when it does not."""
    sid = str((thread or {}).get("session_id") or "")
    if sid not in relay._live_ids(caller):
        return None
    try:
        _sess, skill = await relay._target(caller, sid)
    except HTTPException as exc:
        logger.info(f"ℹ️ relay {caller.profile.id}: thread session {sid[:8]} no longer "
                    f"passes the relay's checks ({exc.status_code})")
        return None
    if skill.id != caller.skill.id:
        return None
    # Read again: the check above may have bound a new session to its conversation.
    thread = await run_on(LIFE_OS_FILES, relay_registry.thread, caller.profile.id, chat,
                          caller.skill.id) or thread
    conversation, title = str(thread.get("conversation") or ""), str(thread.get("title") or "")
    await run_on(LIFE_OS_FILES, relay_registry.touch, caller.profile.id, sid, time.time())
    await record_thread(caller.profile, caller.skill, chat, sid, conversation, title)
    await relay._audit(caller, request, "route", session=sid, outcome=RelayState.ALREADY_OPEN)
    return {"state": RelayState.ALREADY_OPEN, "session_id": sid, "conversation": conversation,
            "title": title, **relay._skill_fields(caller, caller.skill, request)}


async def _best_match(caller: relay._Caller, query: str) -> Optional[Dict[str, Any]]:
    """The skill's best resumable conversation for ``query`` (search order, title
    or topic tier), ``None`` when nothing fits."""
    groups = await conversation_groups(caller.cfg, caller.sessions)
    reply = await relay._search_offerable(caller, query, _SEARCH_LIMIT, groups)
    if not reply["available"]:
        raise _SearchUnavailable(str(reply["reason"]))
    # A path is taken from the skill's own index, never from the hit.
    known = {r["path"]: r for r in await skill_conversations(caller.cfg, caller.skill)
             if r["path"] and r["resumable"]}
    return next((known[hit["path"]] for hit in reply["results"]
                 if hit.get("path") in known and isinstance(hit.get("tier"), int)
                 and hit["tier"] <= _MAX_TIER), None)

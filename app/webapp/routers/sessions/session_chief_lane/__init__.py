"""Hand a session to the chief, or release it, from the session menus.

``POST /api/claude-code/sessions/{sid}/chief-lane`` is passkey-gated
(``middleware.routes``): it moves a session's turn ends and questions between
the owner and the chief. The rules, the registry command and the mailbox event
are :mod:`src.chief.lanes.lane_handover`; this module checks the request against the
live session list and orders the steps.
"""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from fastapi import APIRouter, HTTPException, Request

from app.webapp.route_pools import BOARD_FILES, OUTBOUND, SESSION_HOST, run_on
from app.webapp.routers._helpers import audit_off_loop, client_ip, maybe_json
from app.webapp.routers.board.board_spawn import _resolve_repo_entry
from src import audit, board
from src.chief import identity
from src.chief.lanes import lane_handover
from src.clients import session as session_client
from src.safe_files.safe_redact import redact
from src.webapp_config import WebappConfig

logger = logging.getLogger(__name__)
router = APIRouter()

_FLEET_CONFIG_REPO = "fleet-config"
# Two taps on one session must not both read "not managed" and post two events.
_LOCK = asyncio.Lock()


@router.post("/api/claude-code/sessions/{sid}/chief-lane")
async def session_chief_lane(sid: str, request: Request) -> Dict[str, Any]:
    """Hand ``sid`` to the chief or release it (Tailscale + passkey).

    Body: ``{"action": "hand" | "release", "number": int?}``. ``number`` is the
    issue the owner typed; without it a hand reads the issue off the session, and
    when nothing names one answers ``{"done": false, "needs_issue": true}`` with
    nothing changed. ``event`` says whether the chief was told (``sent``,
    ``skipped``, ``failed``), and ``chief_live`` whether one runs to read it.
    """
    cfg: WebappConfig = request.app.state.webapp_config
    body = await maybe_json(request)
    action = body.get("action")
    if action not in lane_handover.ACTIONS:
        raise HTTPException(status_code=400, detail="action must be hand or release")
    number = body.get("number")
    if number is not None and (not isinstance(number, int) or isinstance(number, bool) or number < 1):
        raise HTTPException(status_code=400, detail="number must be an issue number")
    async with _LOCK:
        sess, chief_live = await _live_session(cfg, sid)
        registry = Path(cfg.chief_managed_file)
        marks = await run_on(BOARD_FILES, lane_handover.read_marks, registry)
        if marks is None:
            raise HTTPException(status_code=503, detail="The chief's lane list can't be read, so nothing was changed")
        _check_offered(action, lane_handover.managed_state(sess, set(marks)))
        if action == lane_handover.HAND:
            issue = await _issue(cfg, sess, number)
            if issue is None:
                return {"done": False, "needs_issue": True, "repo": lane_handover.session_repo(sess)}
            row: Dict[str, Any] = {"repo": issue.repo, "number": issue.number}
            args = ["mark", sid, issue.repo, str(issue.number)]
        else:
            row = marks[sid] if isinstance(marks[sid], dict) else {}
            args = ["unmark", sid]
        await _run_registry(cfg, registry, args)
        told = await run_on(
            BOARD_FILES, lane_handover.publish, Path(cfg.chief_inbox_dir),
            lane_handover.build_event(action, sess, row),
        )
    await audit_off_loop(
        audit.audit_event, "chief_lane", session=sid, action=action,
        repo=row.get("repo"), number=row.get("number"), told=told, client=client_ip(request),
    )
    logger.info("✅ session %s: %s (chief event %s)", sid[:8], action, told)
    return {
        "done": True, "managed": action == lane_handover.HAND, "repo": row.get("repo"),
        "number": row.get("number"), "event": told, "chief_live": chief_live,
    }


async def _live_session(cfg: WebappConfig, sid: str) -> Tuple[Dict[str, Any], bool]:
    """``sid``'s live session, and whether a chief runs; 404 when it is gone."""
    try:
        live: List[Dict[str, Any]] = await run_on(
            SESSION_HOST, session_client.list_sessions, cfg.session_host_port)
    except session_client.SessionHostError as exc:
        raise HTTPException(status_code=502, detail=f"The session list can't be read: {redact(exc)}")
    state = await run_on(BOARD_FILES, board.read_sessions_state, Path(cfg.sessions_state_file))
    live = identity.reconcile_chief_labels(live, state["rows"])
    sess = next((s for s in live if s.get("session_id") == sid), None)
    if sess is None:
        raise HTTPException(status_code=404, detail="This session is no longer running")
    return sess, bool(identity.find_chief(live))


def _check_offered(action: str, managed: Optional[bool]) -> None:
    """409 unless ``action`` is the one the menus offer for this session."""
    if managed is None:
        raise HTTPException(status_code=409, detail="This session can't be handed to the chief")
    if managed is (action == lane_handover.HAND):
        raise HTTPException(status_code=409, detail=(
            "The chief already has this session" if managed else "The chief does not have this session"))


async def _issue(
    cfg: WebappConfig, sess: Dict[str, Any], number: Optional[int]
) -> Optional[lane_handover.Issue]:
    """The typed ``number`` in the session's repo, else the issue the session names."""
    if number is not None:
        return lane_handover.Issue(lane_handover.session_repo(sess), number)
    active = await run_on(
        BOARD_FILES, board.read_active_issues, Path(cfg.sessions_state_file).with_name("active-issues.json"))
    return await run_on(OUTBOUND, lane_handover.session_issue, sess, active["rows"])


async def _run_registry(cfg: WebappConfig, registry: Path, args: List[str]) -> None:
    fleet_config = await run_on(BOARD_FILES, _resolve_repo_entry, cfg, _FLEET_CONFIG_REPO)
    try:
        await run_on(OUTBOUND, lane_handover.run_registry, Path(fleet_config.project_dir), registry, args)
    except lane_handover.HandoverError as exc:
        logger.warning("⚠️ chief lane %s failed: %s", args[0], exc)
        raise HTTPException(status_code=502, detail=redact(exc))

"""The Board drawer's structured steers: Pause, Continue and Restart.

Mounted under :mod:`app.webapp.routers.board.board`. Both routes are passkey-gated
(``middleware.routes._TERMINAL_GUARD_RULES``): each writes into a live
session, and only the owner's tap sends one.

* ``POST /api/board/sessions/{sid}/steer`` sends a fixed steer
  (:data:`src.board.cards.lane_steer.STEER_TEXT`) through the session-host's input
  path and answers with its verdict. A Pause is remembered with its delivery;
  a Continue clears it.
* ``POST /api/board/sessions/{sid}/restart`` quits a Claude session and
  resumes its own conversation in a fresh session in the same project
  folder, so the worktree, branch, uncommitted files and context all carry
  over. The Board drawer offers it on a chief lane, the Code tab's session
  menu on any session that takes it; a lane keeps its chief registry row. The
  PRs and jobs card's Restart on a flagged dead session resumes through it
  too, with nothing to stop: the host has already dropped that session.
"""

from __future__ import annotations

import asyncio
import logging
import os
import subprocess
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from fastapi import APIRouter, HTTPException, Request

from app.webapp.route_pools import BOARD_FILES, OUTBOUND, SESSION_HOST, run_on
from app.webapp.routers._helpers import (
    audit_off_loop,
    client_ip,
    maybe_json,
    safe_int,
    spawn_launcher_session,
)
from app.webapp.routers.board import board_chief
from app.webapp.routers.board.board_spawn import _resolve_repo_entry
from src import audit, board
from src._json_io import read_json_or
from src.board.cards import lane_steer
from src.clients import session as session_client
from src.launching import launcher
from src.launching.flags import build_resume_flags
from src.launching.launcher import spawn_claude_session
from src.safe_files.safe_redact import redact
from src.subprocess_flags import NO_WINDOW
from src.supervisor import sessions as session_parts
from src.webapp_config import WebappConfig

logger = logging.getLogger(__name__)

router = APIRouter()

# How long a quit lane gets to exit before it is killed, and how long after
# the kill before the restart gives up without starting anything.
STOP_WAIT_S = 20.0
KILL_WAIT_S = 5.0
STOP_POLL_S = 0.5

_FLEET_CONFIG_REPO = "fleet-config"


async def _session_facts(
    cfg: WebappConfig, sid: str
) -> Tuple[Dict[str, Any], List[Dict[str, Any]], Dict[str, Any]]:
    """``(session, live, state_rows)`` for ``sid``, its chief label reconciled.

    503 when the session list can't be read, 404 when ``sid`` is not in it.
    """
    live, state, host_error = await board_chief._live_sessions_with_chief_label(cfg)
    if host_error:
        raise HTTPException(status_code=503, detail="The session host is unreachable")
    sess = next((s for s in live if str(s.get("session_id")) == sid), None)
    if sess is None:
        raise HTTPException(status_code=404, detail="That session is not running")
    return sess, live, state["rows"]


@router.post("/api/board/sessions/{sid}/steer")
async def steer_session(sid: str, request: Request) -> Dict[str, Any]:
    """Send one structured steer (Tailscale + passkey).

    Body: ``{"action": "pause"|"continue"}``; the text is the server's own.
    The answer carries the input route's verdict fields plus ``delivery``
    (``delivered``/``pending``/``unconfirmed``/``failed``). A refused send
    is still a 200 with ``delivery: "failed"`` and its ``reason``, so the
    card can show it; nothing here ever sends twice.
    """
    cfg: WebappConfig = request.app.state.webapp_config
    body = await maybe_json(request)
    action = str(body.get("action") or "").strip().lower()
    if action not in lane_steer.ACTIONS:
        raise HTTPException(status_code=400, detail=f"unknown steer: {action or '(none)'}")
    sess, _live, _rows = await _session_facts(cfg, sid)
    refusal = lane_steer.steer_refusal(sess)
    if refusal:
        raise HTTPException(status_code=409, detail=refusal)
    text = lane_steer.STEER_TEXT[action]
    try:
        verdict = await run_on(SESSION_HOST,
            session_client.send_input, cfg.session_host_port, sid, text, True)
        verdict = verdict if isinstance(verdict, dict) else {}
        delivery = lane_steer.delivery_of(verdict)
        reason = "" if delivery == lane_steer.DELIVERED else str(verdict.get("reason") or "")
    except session_client.SessionHostError as exc:
        verdict, delivery, reason = {}, lane_steer.FAILED, str(exc)
    await run_on(BOARD_FILES, _remember, sid, action, delivery, reason)
    await audit_off_loop(
        audit.session_log, sid, "steer", action=action, delivery=delivery,
        reason=reason or None, client=client_ip(request),
    )
    return {
        "action": action,
        "delivery": delivery,
        "reason": reason,
        **{k: v for k, v in verdict.items() if k not in ("ok", "reason")},
    }


def _remember(sid: str, action: str, delivery: str, reason: str) -> None:
    """A Pause is recorded whatever its delivery; a Continue that left the
    session clears it, and one that failed leaves the Pause standing."""
    if action == lane_steer.PAUSE:
        lane_steer.record_pause(sid, delivery, reason)
    elif delivery != lane_steer.FAILED:
        lane_steer.clear_pause(sid)


@router.post("/api/board/sessions/{sid}/restart")
async def restart_lane(sid: str, request: Request) -> Dict[str, Any]:
    """Quit a session and resume its conversation in a new one (Tailscale + passkey).

    Body: ``{"rows": int, "cols": int}``. Everything a restart needs (the
    conversation id, a lane's repo and issue) is resolved before anything
    is stopped, so a refusal leaves the session running. Once it is
    stopped, a failed start is a 502 whose detail says the old session was
    stopped. A session that would not stop is a 502 and nothing is started.
    """
    cfg: WebappConfig = request.app.state.webapp_config
    body = await maybe_json(request)
    rows = safe_int(body, "rows", 40)
    cols = safe_int(body, "cols", 120)
    gone = _gone_session(request, sid)
    if gone is None:
        sess, live, state_rows = await _session_facts(cfg, sid)
        conversation = board.state_sid_for_session(live, state_rows, sid) or ""
        refusal = lane_steer.session_restart_refusal({**sess, "state_sid": conversation})
        if refusal:
            raise HTTPException(status_code=409, detail=refusal)
        project_dir = Path(str(sess.get("project_dir") or ""))
        name = str(sess.get("name") or project_dir.name)
        title = str(sess.get("manual_title") or "")
    else:
        # The supervisor flagged a session that died without a clean end and
        # the host has dropped it, so there is nothing to stop.
        conversation, project_dir = gone.conversation, Path(gone.project_dir)
        name, title = gone.name, gone.title
        if not project_dir.is_dir():
            raise HTTPException(status_code=409, detail="The session's folder no longer exists")
    mark = await run_on(BOARD_FILES, _managed_row, Path(cfg.chief_managed_file), sid)

    if gone is None and not await _stop_and_wait(cfg, sid):
        raise HTTPException(
            status_code=502,
            detail="The session did not stop, so no new session was started",
        )
    await run_on(BOARD_FILES, lane_steer.clear_pause, sid)
    flags = build_resume_flags(cfg, "claude", session_id=conversation, keep_model=True)
    flags = f'{flags} "{lane_steer.RESTART_TEXT}"'
    try:
        session, new_sid = await spawn_launcher_session(
            spawn_claude_session, cfg,
            project_dir=project_dir, name=name, flags=flags, agent="claude",
            rows=rows, cols=cols,
        )
    except Exception as exc:  # noqa: BLE001 -- any spawn failure is reported the same way
        logger.error("❌ lane restart for %s: the old session stopped, the new one failed: %s",
                     sid[:8], exc)
        raise HTTPException(
            status_code=502,
            detail=f"The old session was stopped, but the new one failed to start: {redact(exc)}",
        )
    if title:
        try:
            await run_on(SESSION_HOST, session_client.rename, cfg.session_host_port, new_sid, title)
        except session_client.SessionHostError as exc:
            logger.warning("⚠️ lane restart could not name %s: %s", new_sid[:8], exc)
    if mark is not None:
        await _carry_lane_marks(cfg, sid, new_sid, mark, project_dir)
    await audit_off_loop(
        audit.audit_event, "lane_restart", session=sid, new_session=new_sid,
        conversation=conversation, client=client_ip(request),
    )
    if gone is not None:
        request.app.state.session_watch.forget(sid)
    logger.info("✅ lane %s restarted as %s, resuming conversation %s",
                sid[:8], new_sid[:8], conversation[:8])
    return {"restarted": True, "stopped": True, "old_session": sid, "session": session}


def _gone_session(request: Request, sid: str) -> Optional[session_parts.Seen]:
    """The supervisor's record of ``sid`` when it has left the host without a
    clean end, ``None`` when it is live or was never remembered."""
    watch = getattr(request.app.state, "session_watch", None)
    return watch.gone_session(sid) if watch is not None else None


async def _stop_and_wait(cfg: WebappConfig, sid: str) -> bool:
    """Quit ``sid``, kill it after :data:`STOP_WAIT_S`; whether it is confirmed gone.

    Its PC mirror window closes first, as every stop does.
    """
    port = cfg.session_host_port
    try:
        await run_on(OUTBOUND, launcher.close_mirror_window, sid)
    except Exception as exc:  # noqa: BLE001 -- a stale window never blocks the stop
        logger.warning("⚠️ lane restart: mirror window close raised for %s: %s", sid[:8], exc)
    for mode, wait in (("quit", STOP_WAIT_S), ("kill", KILL_WAIT_S)):
        try:
            await run_on(SESSION_HOST, session_client.stop, port, sid, mode)
        except session_client.SessionHostError as exc:
            logger.info("ℹ️ lane restart: %s of %s refused: %s", mode, sid[:8], exc)
        if await _gone_within(port, sid, wait):
            return True
    return False


async def _gone_within(port: int, sid: str, wait: float) -> bool:
    """Whether ``sid`` is gone within ``wait`` seconds; one request's bounded wait."""
    deadline = time.monotonic() + wait
    # request-budget-exempt: a bounded wait (at most STOP_WAIT_S + KILL_WAIT_S) inside one owner-tapped Restart, never a background loop.
    while time.monotonic() < deadline:
        if await _gone(port, sid):
            return True
        await asyncio.sleep(STOP_POLL_S)
    return await _gone(port, sid)


async def _gone(port: int, sid: str) -> bool:
    """The host dropped ``sid`` (a 404) or lists it as no longer alive."""
    try:
        info = await run_on(SESSION_HOST, session_client.get_session, port, sid)
    except session_client.SessionHostError as exc:
        return exc.status == 404
    return not info.get("alive")


def _managed_row(path: Path, sid: str) -> Optional[Dict[str, Any]]:
    """The chief's registry row for ``sid`` (``repo``, ``number``), ``None`` when absent."""
    rows = read_json_or(path, {}, "chief-managed registry", expect=dict)
    row = rows.get(sid) if isinstance(rows, dict) else None
    return row if isinstance(row, dict) else None


async def _carry_lane_marks(
    cfg: WebappConfig, old_sid: str, new_sid: str,
    mark: Optional[Dict[str, Any]], project_dir: Path,
) -> None:
    """Point the chief's lane registry and the issue's active marker at the new session.

    Best-effort, logged: the new session is already running, and a missed
    mark only costs the Board its lane chip until the lane writes its own.
    """
    repo = str((mark or {}).get("repo") or "")
    number = (mark or {}).get("number")
    if not repo or not isinstance(number, int):
        logger.warning("⚠️ lane restart: no registry row for %s, so nothing re-marked", old_sid[:8])
        return
    try:
        fleet = _resolve_repo_entry(cfg, _FLEET_CONFIG_REPO)
    except HTTPException:
        logger.warning("⚠️ lane restart: %s is not in the projects folder", _FLEET_CONFIG_REPO)
        return
    lib = Path(fleet.project_dir) / "skills" / "_lib"
    python = Path(fleet.project_dir) / ".venv" / "Scripts" / "python.exe"
    await _run_lib(python, [str(lib / "chief_managed.py"), "mark", new_sid, repo, str(number)])
    branch = await run_on(BOARD_FILES, _marker_branch, cfg, old_sid)
    if branch:
        await _run_lib(
            python, [str(lib / "active_issue.py"), "add", str(project_dir), str(number), branch],
            owner=new_sid,
        )


def _marker_branch(cfg: WebappConfig, old_sid: str) -> str:
    """The branch of the active-issue marker ``old_sid`` owned, ``""`` when none."""
    path = Path(cfg.sessions_state_file).with_name("active-issues.json")
    rows = read_json_or(path, {}, "active issues", expect=dict)
    for row in (rows or {}).values():
        if isinstance(row, dict) and row.get("owner_session_id") == old_sid:
            return str(row.get("branch") or "")
    return ""


async def _run_lib(python: Path, args: List[str], *, owner: str = "") -> None:
    """Run one fleet-config helper; ``owner`` becomes the row's owning session."""
    env = {k: v for k, v in os.environ.items() if k not in ("CLAUDE_PID", "APP_LAUNCHER_SESSION_ID")}
    if owner:
        env["APP_LAUNCHER_SESSION_ID"] = owner
    try:
        done = await run_on(OUTBOUND,
            subprocess.run, [str(python), *args],
            capture_output=True, timeout=10, env=env, creationflags=NO_WINDOW,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        logger.warning("⚠️ lane restart: %s failed: %s", Path(args[0]).name, exc)
        return
    if done.returncode != 0:
        logger.warning("⚠️ lane restart: %s exited %s: %s", Path(args[0]).name,
                       done.returncode, (done.stderr or b"")[-300:])

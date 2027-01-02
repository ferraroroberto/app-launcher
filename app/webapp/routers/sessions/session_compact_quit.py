"""Session menu Compact and quit: ``POST …/sessions/{sid}/compact-and-quit``.

The sequencing is :mod:`app.webapp.compact_quit`; this route refuses the rows
the menu does not offer it on and binds it to one session-host session.
"""

from __future__ import annotations

from typing import Any, Dict

from fastapi import APIRouter, HTTPException, Request

from app.webapp import compact_quit
from app.webapp.route_pools import SESSION_HOST, run_on
from app.webapp.routers._helpers import audit_off_loop, client_ip
from app.webapp.routers.sessions.session_transcript import resolve_source
from app.webapp.routers.sessions.sessions import quit_session
from src import audit
from src.board.owner.owner_sessions import is_channel
from src.clients import session as session_client

router = APIRouter()


def _refusal(session: Dict[str, Any]) -> str:
    """Why this row has no Compact and quit (``canCompactAndQuit``, ``sessions.js``)."""
    if str(session.get("agent") or "claude").lower() != "claude":
        return "Only a Claude session can be compacted."
    # A detached session's Stop is a force kill, never a graceful quit.
    if session.get("kind") == "remote":
        return "A detached session cannot be quit gracefully."
    if session.get("label") == "chief" or session.get("name") == "chief":
        return "The chief's session is not quit from here."
    if is_channel(session):
        return "A Telegram session is not quit from here."
    return ""


@router.post("/api/claude-code/sessions/{sid}/compact-and-quit")
async def session_compact_and_quit(sid: str, request: Request) -> Dict[str, Any]:
    """Send ``/compact``; quit the session once the compaction is recorded (passkey).

    Answers as soon as the command is sent. The wait and its outcome show on the
    session's row in the list (``compact_quit``).
    """
    cfg = request.app.state.webapp_config
    port = cfg.session_host_port
    reason, _flavor, path, _agent, _why, session = await resolve_source(sid, cfg)
    if session is None:
        status = 404 if reason == "session_not_found" else 503
        raise HTTPException(status_code=status, detail=reason)
    refusal = _refusal(session)
    if refusal:
        raise HTTPException(status_code=409, detail=refusal)
    if path is None:
        raise HTTPException(
            status_code=409,
            detail="No transcript found, so the finish could not be seen. Nothing was sent.")
    if compact_quit.in_flight(sid):
        raise HTTPException(status_code=409, detail="Already compacting.")

    async def send_compact() -> Dict[str, Any]:
        verdict = await run_on(SESSION_HOST, session_client.send_input, port, sid, "/compact", True)
        return verdict if isinstance(verdict, dict) else {}

    async def alive() -> bool:
        try:
            info = await run_on(SESSION_HOST, session_client.get_session, port, sid)
        except session_client.SessionHostError as exc:
            # Unreachable is not gone: keep waiting, the bound ends it.
            return exc.status != 404
        return info.get("alive") is not False

    client = client_ip(request)

    async def quit_now() -> None:
        await quit_session(cfg, sid, "quit", client)

    try:
        await compact_quit.start(
            sid, path, send_compact=send_compact, alive=alive, quit_session=quit_now)
    except session_client.SessionHostError as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc))
    except OSError:
        raise HTTPException(status_code=409, detail="The transcript could not be read. Nothing was sent.")
    except compact_quit.NotSubmitted:
        raise HTTPException(
            status_code=502, detail="/compact is in the input box but Enter was never sent.")
    await audit_off_loop(audit.audit_event, "session_compact_quit", session=sid, client=client)
    return {"ok": True}

"""The Board's permission card routes: read Claude Code's permission prompt
off a live terminal, and answer it with Allow once or Deny.

    GET  /api/claude-code/sessions/{sid}/permission-prompt
    POST /api/claude-code/sessions/{sid}/permission-answer

The same screen read and PTY typing as the plan picker
(``app.webapp.routers.sessions.session_screen``), over
``src.session_view.screen.permission_prompt``. Only the owner's own sessions and
channel sessions (``src.board.owner.owner_sessions``): a chief lane or the chief is
refused here as well as given no card, so only the owner, by a Board tap or a
spoken answer, ever answers a prompt. Each route has its own
``_TERMINAL_GUARD_RULES`` row (passkey).
"""

from __future__ import annotations

import functools
import logging
from pathlib import Path
from typing import Any, Dict, Optional

from fastapi import APIRouter, HTTPException, Request

from app.webapp.chief_fallback import managed_sids
from app.webapp.hot_poll import BuildSteps, session_poll
from app.webapp.route_pools import SESSION_FILES, run_on
from app.webapp.routers._helpers import audit_off_loop, maybe_json
from app.webapp.routers.sessions import session_screen as screen
from src import audit
from src.board.owner import owner_sessions
from src.session_view.screen import permission_prompt
from src.webapp_config import WebappConfig

logger = logging.getLogger(__name__)

router = APIRouter()

_PROMPT_SEEN: Dict[str, str] = {}


def _no_prompt(reason: str) -> Dict[str, Any]:
    return {"available": False, "showing": False, "recognised": False, "answerable": False,
            "reason": reason, "title": "", "text": "", "question": "", "options": [],
            "allow": None, "deny": None}


async def _owner_refusal(cfg: WebappConfig, session: Optional[Dict[str, Any]]) -> Optional[str]:
    if session is None:
        return None
    managed = await run_on(SESSION_FILES, managed_sids, Path(cfg.chief_managed_file))
    return owner_sessions.not_owner_reason(session, managed)


@router.get("/api/claude-code/sessions/{sid}/permission-prompt")
async def session_permission_prompt(sid: str, request: Request) -> Dict[str, Any]:
    """The permission prompt on the session's terminal now, if any, exactly
    as the screen shows it (Tailscale + passkey). Polled by the Board's
    permission card. ``reason`` tells apart a session that is gone, a
    detached one (no screen to read), one that isn't the owner's
    (``not_owner``), an unreadable capture and a screen with no prompt;
    ``recognised: false`` is a prompt the parser can't read, offered as Open
    session only. Built through a per-session hot poll like ``/plan-picker``.
    """
    cfg: WebappConfig = request.app.state.webapp_config
    poll = session_poll(request.app.state, "GET permission-prompt", sid)
    return await poll.get(functools.partial(_build_permission_prompt, cfg, sid))


async def _build_permission_prompt(cfg: WebappConfig, sid: str, steps: BuildSteps) -> Dict[str, Any]:
    reason, session, lines = await screen._read_screen(cfg, sid, steps)
    if reason is None or reason == "detached":
        refusal = await _owner_refusal(cfg, session)
        if refusal is not None:
            return {**_no_prompt("not_owner"), "detail": refusal}
    if reason is not None:
        if reason == "session_not_found":
            _PROMPT_SEEN.pop(sid, None)
        else:
            screen._log_screen(_PROMPT_SEEN, "permission prompt", sid, reason)
        return _no_prompt(reason)
    prompt = permission_prompt.parse_permission_prompt(lines)
    if prompt is None:
        screen._log_screen(_PROMPT_SEEN, "permission prompt", sid, "not showing")
        return {**_no_prompt("not_showing"), "available": True}
    screen._log_screen(
        _PROMPT_SEEN, "permission prompt", sid,
        "showing" if prompt["recognised"] else "showing, not recognised",
        f"{len(prompt['options'])} options",
    )
    return {
        "available": True, "showing": True, "recognised": prompt["recognised"],
        "answerable": prompt["recognised"], "reason": None,
        **{k: prompt[k] for k in ("title", "text", "question", "options", "allow", "deny")},
    }


@router.post("/api/claude-code/sessions/{sid}/permission-answer")
async def session_permission_answer(sid: str, request: Request) -> Dict[str, Any]:
    """Answer the permission prompt on one of the owner's own sessions.

    Body: ``{"answer": "allow" | "deny", "option": n, "label": str,
    "title": str, "text": str}`` — what the card showed. The screen is read
    again here, at send time, and the digit goes in only when the same prompt
    is up and that digit still carries that label
    (``src.session_view.screen.permission_prompt.answer_keys``); otherwise it is a
    409 and nothing is typed. A session that isn't the owner's is a 403.

    ``delivered`` is ``"unconfirmed"``: the prompt leaving the screen is the
    confirmation, which the card waits for.
    """
    cfg: WebappConfig = request.app.state.webapp_config
    body = await maybe_json(request)
    reason, session, lines = await screen._read_screen(cfg, sid)
    screen._refuse_if_host_unreachable(reason)
    if reason == "session_not_found":
        raise HTTPException(status_code=409, detail="This session is no longer running")
    refusal = await _owner_refusal(cfg, session)
    if refusal is not None:
        logger.info("ℹ️ permission answer %s refused: %s", sid[:8], refusal)
        raise HTTPException(status_code=403, detail=f"{refusal}: only your own sessions and channel sessions are answered here")
    if reason == "detached":
        raise HTTPException(
            status_code=409,
            detail="The session is detached, so its screen can't be read: answer it in the PC console",
        )
    if reason is not None:
        raise HTTPException(
            status_code=409,
            detail="The terminal's screen can't be read, so nothing was sent",
        )
    prompt = permission_prompt.parse_permission_prompt(lines)
    answer = body.get("answer")
    try:
        keys = permission_prompt.answer_keys(
            prompt, answer, body.get("option"), body.get("label"), body.get("title"), body.get("text"),
        )
    except permission_prompt.PromptChanged as exc:
        logger.info("ℹ️ permission answer %s refused: %s", sid[:8], exc)
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    try:
        await screen._type_into_pty(cfg.session_host_port, sid, keys)
    except screen._PartialAnswer as exc:
        await audit_off_loop(
            audit.session_log, sid, "permission_answer", kind=answer, steps=len(keys),
            reason="error", sent=exc.sent, detail=exc.detail[:200],
        )
        logger.info("⚠️ permission answer %s failed: %s", sid[:8], exc.detail[:200])
        raise HTTPException(status_code=502, detail="Answer not sent: nothing reached the terminal") from exc
    await audit_off_loop(
        audit.session_log, sid, "permission_answer", kind=answer, steps=len(keys), reason="unverified"
    )
    logger.info("⌨️ permission answer %s typed (%s, option %s)", sid[:8], answer, body.get("option"))
    return {"ok": True, "delivered": "unconfirmed", "answer": answer}

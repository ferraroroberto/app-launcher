"""Remove a chief question from the Board without answering it.

    POST /api/board/chief/questions/{qid}/dismiss → drop one waiting question
        from the chief's plan through fleet-config's ``plan dismiss`` verb; no
        message goes to the chief (Tailscale + passkey, as every
        ``/api/board/chief/`` route)

Answering a moot question costs a chief turn and leaves the chief to read the
answer as "drop it"; this removes it deterministically instead. Owner checks
keep their own sheet and flow in ``board_owner.py``, whose router mounts this
one, so it reaches ``board.router`` with the answers.
"""

from __future__ import annotations

import logging
from typing import Any, Dict

from fastapi import APIRouter, HTTPException, Request

from app.webapp.route_pools import OUTBOUND, run_on
from app.webapp.routers._helpers import maybe_json
from src.chief.planning import plan_dismiss
from src.safe_files.safe_redact import redact
from src.webapp_config import WebappConfig

logger = logging.getLogger(__name__)
router = APIRouter()


@router.post("/api/board/chief/questions/{qid}/dismiss")
async def post_question_dismiss(qid: str, request: Request) -> Dict[str, Any]:
    """Body ``{"updated_at": <the plan stamp the Board showed>}``.

    200 ``{"dismissed": true, "updated_at"}`` once removed, ``{"dismissed":
    false, "reason": "none"}`` when it was no longer waiting (nothing written).
    409 when the plan changed since the Board read it, so a question re-asked
    after the sheet opened is never removed; 400 on a bad id or stamp; 503
    when fleet-config cannot run the verb.
    """
    body = await maybe_json(request)
    try:
        question_id = plan_dismiss.valid_id(qid)
        stamp = plan_dismiss.valid_stamp(body.get("updated_at"))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    cfg: WebappConfig = request.app.state.webapp_config
    try:
        result = await run_on(
            OUTBOUND, plan_dismiss.dismiss, cfg.fleet_config_dir, cfg.chief_plan_file, question_id, stamp,
        )
    except plan_dismiss.DismissUnavailable as exc:
        raise HTTPException(status_code=503, detail=redact(exc)) from exc
    if result.outcome == plan_dismiss.STALE:
        raise HTTPException(
            status_code=409,
            detail="The chief changed its questions since this was shown, so it was not removed. "
                   "Check the Board and try again.",
        )
    if result.outcome == plan_dismiss.NONE:
        return {"dismissed": False, "reason": "none"}
    return {"dismissed": True, "updated_at": result.updated_at}

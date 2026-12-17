"""Settings › Security › Voice connector: its switches, URLs and recent calls.

    GET  /api/voice-connector         {enabled, state, problems, vendors: [...], calls, calls_readable}
    POST /api/voice-connector/switch  {target: "master" | <vendor>, on: bool} -> {target, on, confirmed, problems}

The work is :mod:`src.voice_connector.switches`. A switch publishes or
withdraws an endpoint that can read every session, so its path carries the
passkey gate (``src/middleware/routes.py``): this PC, or a tailnet device that
has passed its passkey, never the public tunnel. The read takes the bearer
middleware like every ``/api/*`` route, and runs only when the sheet opens:
nothing polls it.
"""

from __future__ import annotations

from typing import Any, Dict

from fastapi import APIRouter, HTTPException, Request

from app.webapp.route_pools import APP_PROBES, MISC_FILES, run_on
from app.webapp.routers._helpers import maybe_json
from src.voice_connector import switches
from src.webapp_config import WebappConfig, update_webapp_config

router = APIRouter()


@router.get("/api/voice-connector")
async def voice_connector_state(request: Request) -> Dict[str, Any]:
    cfg: WebappConfig = request.app.state.webapp_config
    return await run_on(MISC_FILES, switches.describe, cfg.voice_connector)


@router.post("/api/voice-connector/switch")
async def voice_connector_switch(request: Request) -> Dict[str, Any]:
    body = await maybe_json(request)
    target, on = body.get("target"), body.get("on")
    if not isinstance(target, str) or not isinstance(on, bool):
        raise HTTPException(status_code=422, detail="target must be a name and on must be true or false")
    cfg: WebappConfig = request.app.state.webapp_config

    def save(block: Dict[str, Any]) -> None:
        request.app.state.webapp_config = update_webapp_config(voice_connector=block)

    try:
        return await run_on(APP_PROBES, switches.apply, cfg.voice_connector, target, on, save)
    except switches.SwitchError as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc)) from exc

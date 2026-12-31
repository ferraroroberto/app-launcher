"""Settings > This PC > Diagnostics.

``GET /api/diagnostics/incidents``      -> ``{incidents: [...], error}``, newest first
``GET /api/diagnostics/log?minutes=15`` -> every log's lines in that window, as text
``GET /api/diagnostics/lane-trail?minutes=15`` -> each chief lane's turn ends in that
window and whether they reached the chief (``src/chief/lanes/wake_trail.py``)

All are passkey-gated (``src/middleware/routes.py``): the logs name sessions
and paths. An incident list that cannot be read answers with ``error`` set,
never as an empty list.
"""

from __future__ import annotations

import logging
from typing import Any, Dict

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import PlainTextResponse

from app.webapp.route_pools import MISC_FILES, run_on
from src.chief.lanes import wake_trail
from src.monitoring import heal_incidents, log_window

logger = logging.getLogger(__name__)
router = APIRouter()


def _require_window(minutes: int) -> None:
    if minutes not in log_window.WINDOWS_MINUTES:
        raise HTTPException(status_code=400, detail=f"minutes must be one of {list(log_window.WINDOWS_MINUTES)}")


@router.get("/api/diagnostics/incidents")
async def list_incidents() -> Dict[str, Any]:
    try:
        rows = await run_on(MISC_FILES, heal_incidents.load)
    except heal_incidents.UnreadableStore as exc:
        logger.warning(f"⚠️ incidents not read: {exc}")
        # security-exempt: the message is built from a constant file name and an exception class name
        return {"incidents": [], "error": str(exc)}
    return {"incidents": [heal_incidents.page_row(row) for row in rows], "error": ""}


@router.get("/api/diagnostics/log")
async def read_log_window(request: Request, minutes: int = 60) -> PlainTextResponse:
    _require_window(minutes)
    try:
        text = await run_on(MISC_FILES, log_window.build, request.app.state.webapp_config, minutes)
    except OSError as exc:
        logger.warning(f"⚠️ diagnostics not collected: {exc}")
        raise HTTPException(status_code=500, detail="The logs could not be read") from exc
    return PlainTextResponse(text)


@router.get("/api/diagnostics/lane-trail")
async def lane_trail(request: Request, minutes: int = 60) -> Dict[str, Any]:
    _require_window(minutes)
    return await run_on(MISC_FILES, wake_trail.build_from_config, request.app.state.webapp_config, minutes)

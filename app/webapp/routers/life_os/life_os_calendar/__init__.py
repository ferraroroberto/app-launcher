"""Settings > Life OS > Google Calendar: the connection row and the calendar picker.

``GET /api/google/connection`` is what the vendored connection row reads.
``GET /api/skill-repo/calendar/calendars`` lists the calendars skills could be
allowed to write to. The switches and the picked ids are plain config fields,
saved through ``POST /api/config``.

The route helper takes a fixed token path, and here it follows the configured
Life OS folder, so this router calls the helper's payload function per request.
Auth is the app-level ``BearerTokenMiddleware``: the connection row (a masked
account) needs the bearer token like every ``/api/*`` route, and the calendar
names also need the passkey and Tailscale, by their row in
``src.middleware``'s guard table. Both calls reach Google, so they run off the event loop and only when
Settings or the sheet is opened.
"""

from __future__ import annotations

from typing import Any, Dict

from fastapi import APIRouter, Request, Response

from app.webapp.route_pools import OUTBOUND, run_on
from src.google_connection_routes import connection_payload
from src.life_os import google_calendar
from src.webapp_config import WebappConfig

router = APIRouter()


@router.get("/api/google/connection")
async def get_google_connection(request: Request, response: Response) -> Dict[str, Any]:
    cfg: WebappConfig = request.app.state.webapp_config
    response.headers["Cache-Control"] = "no-store"
    declared = google_calendar.connection(cfg.life_os_dir)
    return {"connections": [await run_on(OUTBOUND, connection_payload, declared)]}


@router.get("/api/skill-repo/calendar/calendars")
async def get_calendars(request: Request, response: Response) -> Dict[str, Any]:
    cfg: WebappConfig = request.app.state.webapp_config
    response.headers["Cache-Control"] = "no-store"
    return await run_on(OUTBOUND, google_calendar.writable_calendars, cfg.life_os_dir)

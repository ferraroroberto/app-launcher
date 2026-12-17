"""Settings > Security > Tunnels: every fleet tunnel, its switch and its log.

    GET  /api/security/tunnels                      {tunnels: [...], process_list, default_minutes}
    POST /api/security/tunnels/{id}                 {on: bool, minutes?: int} -> {state, confirmed, until}
    GET  /api/security/tunnels/log                  {events: [...], retention_days}
    GET  /api/security/tunnels/{id}/cloudflared-log {found, lines}

The work is :mod:`src.tunnels`. A switch opens or closes a public endpoint,
so its path carries the passkey gate (``src/middleware/routes.py``): this PC,
or a tailnet device that has passed its passkey, never the public tunnel.
Every switch-on sends a ``tunnel_on`` push. The reads take the app-level
bearer middleware that gates every ``/api/*`` route.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Dict

from fastapi import APIRouter, HTTPException, Request

from app.webapp.route_pools import APP_PROBES, MISC_FILES, run_on
from app.webapp.routers._helpers import maybe_json
from src import tunnels, web_push
from src.middleware.trust import is_pc_itself
from src.tunnels import catalog, events

router = APIRouter()


def _actor(request: Request) -> str:
    client_host = request.client.host if request.client else ""
    if is_pc_itself(client_host, request.headers):
        return "this PC"
    return f"device {client_host}" if client_host else "a device"


def _push_on(tunnel: catalog.Tunnel, actor: str, until: str) -> None:
    try:
        ends = datetime.fromisoformat(until).astimezone().strftime("%H:%M")
    except ValueError:
        ends = "?"
    web_push.notify(
        web_push.KIND_TUNNEL_ON, f"{tunnel.id}:{until}",
        f"Tunnel on: {tunnel.name}", f"Public until {ends}, switched on by {actor}.", "/",
    )


@router.get("/api/security/tunnels")
async def list_tunnels() -> Dict[str, Any]:
    return await run_on(APP_PROBES, tunnels.describe)


@router.get("/api/security/tunnels/log")
async def tunnel_log() -> Dict[str, Any]:
    return {"events": await run_on(MISC_FILES, events.recent), "retention_days": events.RETENTION_DAYS}


@router.get("/api/security/tunnels/{tunnel_id}/cloudflared-log")
async def cloudflared_log(tunnel_id: str) -> Dict[str, Any]:
    tunnel = await run_on(MISC_FILES, catalog.find, tunnel_id)
    if tunnel is None:
        raise HTTPException(status_code=404, detail=f"no tunnel {tunnel_id!r}")
    return await run_on(MISC_FILES, events.cloudflared_tail, tunnel)


@router.post("/api/security/tunnels/{tunnel_id}")
async def switch_tunnel(tunnel_id: str, request: Request) -> Dict[str, Any]:
    body = await maybe_json(request)
    on = body.get("on")
    if not isinstance(on, bool):
        raise HTTPException(status_code=422, detail="on must be true or false")
    minutes = body.get("minutes")
    if minutes is not None and (isinstance(minutes, bool) or not isinstance(minutes, int)):
        raise HTTPException(status_code=422, detail="minutes must be a whole number")
    try:
        return await run_on(
            APP_PROBES, tunnels.set_switch, tunnel_id, on, _actor(request), minutes, notify=_push_on,
        )
    except tunnels.TunnelError as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc)) from exc

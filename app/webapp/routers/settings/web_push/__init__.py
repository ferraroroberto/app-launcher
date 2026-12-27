"""Settings › Notifications: web push subscribe, unsubscribe and per-device switches.

``GET /api/web-push`` is what any page may read: the install's public key, the
kinds and whether this instance sends at all (a worktree or the gate's webapp
says why not). Everything under ``/api/web-push/`` changes or reads one
device's subscription and sits behind the passkey gate
(``src/middleware/routes.py``). A device is named by its push endpoint, sent
in the body, never in a URL. ``GET /push-sw.js`` serves the service worker at
the root, so its scope covers the whole app.
"""

from __future__ import annotations

import logging
from typing import Any, Dict

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response

from app.webapp.route_pools import BOARD_FILES, run_on
from app.webapp.routers._helpers import STATIC_DIR, maybe_json
from src import instance_role, web_push

logger = logging.getLogger(__name__)

router = APIRouter()

SERVICE_WORKER = STATIC_DIR / "push" / "push-sw.js"

KIND_LABELS = {
    web_push.KIND_CHIEF_QUESTION: "Chief questions",
    web_push.KIND_NEEDS_YOU: "Your session needs you",
    web_push.KIND_FAILED: "Job or pipeline failed",
    web_push.KIND_LANE_MERGED: "Lane merged",
}


def _endpoint(body: Dict[str, Any]) -> str:
    endpoint = str(body.get("endpoint") or "")
    if not endpoint:
        raise HTTPException(status_code=400, detail="endpoint is required")
    return endpoint


@router.get("/push-sw.js")
async def service_worker() -> Response:
    body = await run_on(BOARD_FILES, SERVICE_WORKER.read_bytes)
    return Response(
        content=body,
        media_type="text/javascript",
        headers={"Cache-Control": "no-cache"},
    )


@router.get("/api/web-push")
async def web_push_status() -> Dict[str, Any]:
    canonical, reason = instance_role.canonical_instance()
    return {
        # Only the instance that sends makes a key pair: a worktree's would
        # subscribe a phone to pushes that never come.
        "public_key": await run_on(BOARD_FILES, web_push.public_key) if canonical else None,
        "sends": canonical,
        "reason": None if canonical else reason,
        "kinds": [{"id": k, "label": label} for k, label in KIND_LABELS.items()],
        "quiet_default": web_push.QUIET_DEFAULT,
    }


@router.post("/api/web-push/device")
async def web_push_device(request: Request) -> Dict[str, Any]:
    endpoint = _endpoint(await maybe_json(request))
    prefs = await run_on(BOARD_FILES, web_push.device_view, endpoint)
    return {"subscribed": prefs is not None, "prefs": prefs}


@router.post("/api/web-push/subscribe")
async def web_push_subscribe(request: Request) -> Dict[str, Any]:
    body = await maybe_json(request)
    try:
        prefs = await run_on(BOARD_FILES, web_push.subscribe, body.get("subscription"))
    except web_push.SubscriptionError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"subscribed": True, "prefs": prefs}


@router.post("/api/web-push/unsubscribe")
async def web_push_unsubscribe(request: Request) -> Dict[str, Any]:
    endpoint = _endpoint(await maybe_json(request))
    removed = await run_on(BOARD_FILES, web_push.unsubscribe, endpoint)
    return {"subscribed": False, "removed": removed}


@router.post("/api/web-push/prefs")
async def web_push_prefs(request: Request) -> Dict[str, Any]:
    body = await maybe_json(request)
    endpoint = _endpoint(body)
    prefs = await run_on(BOARD_FILES, web_push.update_prefs, endpoint, body)
    if prefs is None:
        raise HTTPException(status_code=404, detail="this device is not subscribed")
    return {"subscribed": True, "prefs": prefs}

"""Pinning one Life OS conversation above its skill's list.

    POST /api/skill-repo/skills/{id}/conversations/pin → {file, pinned}
                                                      (Tailscale + passkey)

Mounted on ``life_os.router`` via ``include_router``. Stored beside the skill
pins, in ``life_os_conversation_pins``; the list and the search return each
row's ``pinned``.
"""

from __future__ import annotations

from pathlib import PureWindowsPath
from typing import Any, Dict

from fastapi import APIRouter, HTTPException, Request

from app.webapp.routers._helpers import maybe_json
from src.life_os.live_state import conversation_id
from src.webapp_config import WebappConfig, update_webapp_config

router = APIRouter()


@router.post("/api/skill-repo/skills/{skill_id}/conversations/pin")
async def pin_conversation(skill_id: str, request: Request) -> Dict[str, Any]:
    """Pin or unpin one conversation: ``{"file": "<capture>.md", "pinned": true|false}``.

    The skill pins' contract: idempotent, and the id is not checked against the
    index, because a stale one matches nothing. ``file`` must be a bare capture
    name, so an entry always reads ``<skill>/<file>``.
    """
    body = await maybe_json(request)
    filename = str(body.get("file") or "").strip()
    # A Windows path splits on both slashes, so this refuses either kind.
    if not filename.endswith(".md") or PureWindowsPath(filename).name != filename:
        raise HTTPException(status_code=400, detail="file is not a conversation capture name")
    if not isinstance(body.get("pinned"), bool):
        raise HTTPException(status_code=400, detail='send {"file": "...", "pinned": true or false}')
    entry = conversation_id(skill_id, filename)
    cfg: WebappConfig = request.app.state.webapp_config
    pins = [pin for pin in cfg.life_os_conversation_pins if pin != entry]
    if body["pinned"]:
        pins.append(entry)
    request.app.state.webapp_config = update_webapp_config(life_os_conversation_pins=pins)
    return {"ok": True, "skill": skill_id, "file": filename, "pinned": body["pinned"]}

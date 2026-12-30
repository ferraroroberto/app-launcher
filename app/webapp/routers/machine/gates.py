"""``GET /api/gates``: the gates starting, running or queued on this PC, read-only.

The reading is :mod:`src.monitoring.gates`, over fleet-config's hooks-state
folder: the one its sessions-state file sits in.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict

from fastapi import APIRouter, Request

from app.webapp.route_pools import MISC_FILES, run_on
from src.monitoring import gates
from src.webapp_config import WebappConfig

router = APIRouter()


@router.get("/api/gates")
async def get_gates(request: Request) -> Dict[str, Any]:
    cfg: WebappConfig = request.app.state.webapp_config
    return await run_on(MISC_FILES, gates.read, Path(cfg.sessions_state_file).parent)

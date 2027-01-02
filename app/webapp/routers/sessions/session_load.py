"""A live session's share of the machine, and the processes behind it.

``GET /api/claude-code/sessions/{sid}/load`` backs the sheet a Code row's CPU
percentage opens: the session's reading plus its lane's processes (name, CPU share,
memory; no command line or path leaves the hub). Public, token-gated, like the
list the figure sits in.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, Optional

from fastapi import APIRouter, Request

from app.webapp.route_pools import OUTBOUND, run_on
from src import board
from src.board.cards import card_summary
from src.clients import hub_url
from src.monitoring import lane_load
from src.webapp_config import WebappConfig

router = APIRouter()


def reading_for(cfg: WebappConfig, sid: str) -> Optional[Dict[str, Any]]:
    """One session's reading, or ``None`` when unknown. Blocking."""
    base = hub_url.base_url(cfg)
    if not base:
        return None
    active = board.read_active_issues(
        Path(cfg.sessions_state_file).with_name("active-issues.json"))
    issue = card_summary.lane_issues(active["rows"], {}).get(sid) or ""
    return lane_load.readings(base, [(sid, issue)]).get(sid)


def _details(cfg: WebappConfig, sid: str) -> Dict[str, Any]:
    listed = lane_load.processes(hub_url.base_url(cfg), sid)
    return {"load": reading_for(cfg, sid), **listed}


@router.get("/api/claude-code/sessions/{sid}/load")
async def session_load(sid: str, request: Request) -> Dict[str, Any]:
    """``{load, state, processes, total}``; ``state`` is ``unknown`` when the
    process list could not be read, never an empty ``ok`` list."""
    cfg: WebappConfig = request.app.state.webapp_config
    return await run_on(OUTBOUND, _details, cfg, sid)

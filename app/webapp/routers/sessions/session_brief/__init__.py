"""The brief a chief-dispatched lane was started with, for the session menus' Brief item.

``GET /api/claude-code/sessions/{sid}/brief`` is passkey-gated like the other
routes that return brief text. The lane's issue comes from the active-issue
markers, never from the browser (:mod:`src.session_view.lane_links`).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, Optional, Tuple

from fastapi import APIRouter, HTTPException, Request

from app.webapp.route_pools import BOARD_FILES, run_on
from src import board
from src.board.cards import card_summary
from src.session_view import lane_links
from src.webapp_config import WebappConfig

router = APIRouter()


def _read(cfg: WebappConfig, sid: str) -> Tuple[Optional[str], Optional[str]]:
    active = board.read_active_issues(
        Path(cfg.sessions_state_file).with_name("active-issues.json"))
    issue = card_summary.lane_issues(active["rows"], {}).get(sid)
    return issue, lane_links.brief_for(issue)


@router.get("/api/claude-code/sessions/{sid}/brief")
async def session_brief(sid: str, request: Request) -> Dict[str, Any]:
    """``{issue, text}``; 404 when the session works on no issue or none is on file."""
    cfg: WebappConfig = request.app.state.webapp_config
    issue, text = await run_on(BOARD_FILES, _read, cfg, sid)
    if issue is None:
        raise HTTPException(status_code=404, detail="This session has no issue")
    if text is None:
        raise HTTPException(status_code=404, detail=f"No brief is on file for {issue}")
    return {"issue": issue, "text": text}

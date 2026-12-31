"""``GET /api/board/next-to-start``: the queued lanes that start next, and what holds each.

Read-only (board token only). The rule is fleet-config's drain
(:mod:`src.chief.lanes.next_start`); one reading is a process and a GitHub
read, so the route answers from a snapshot that is rebuilt only while the Code
tab polls it. Mounted on ``board.router`` like :mod:`board_reads`.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any, Dict

from fastapi import APIRouter, Request

from app.webapp.demand_cache import DemandCache
from app.webapp.route_pools import BOARD_FILES, OUTBOUND, SESSION_HOST, run_on
from app.webapp.routers.board.board_spawn import read_live_sessions
from src import board
from src.chief import identity
from src.chief.lanes import next_start
from src.webapp_config import WebappConfig

router = APIRouter()

# A reading takes a few seconds of a process, so it runs once a minute; the
# page polls twice as often, which keeps it inside the demand window.
NEXT_TICK_S = 60.0
NEXT_DEMAND_S = 90.0


async def _build(app: Any) -> Dict[str, Any]:
    cfg: WebappConfig = app.state.webapp_config
    (live, host_error), state = await asyncio.gather(
        run_on(SESSION_HOST, read_live_sessions, cfg.session_host_port),
        run_on(BOARD_FILES, board.read_sessions_state, Path(cfg.sessions_state_file)),
    )
    if host_error is not None:
        # An unread session list would count as no live lane.
        return next_start.unknown(f"live sessions not read: {host_error}")
    live = identity.reconcile_chief_labels(live, state["rows"])
    chief = identity.find_chief(live)
    cards = await run_on(BOARD_FILES, board.merge_sessions, live, state["rows"])
    chief_sid = str(chief.get("session_id") or "") if chief else None
    return await run_on(OUTBOUND, next_start.read, cfg, chief_sid, cards)


def next_start_cache(app: Any) -> DemandCache[Dict[str, Any]]:
    """The app's next-to-start snapshot."""
    cache = getattr(app.state, "next_start_cache", None)
    if cache is None:
        cache = app.state.next_start_cache = DemandCache(
            "GET /api/board/next-to-start", lambda: _build(app),
            tick_s=NEXT_TICK_S, demand_s=NEXT_DEMAND_S, max_age_s=3 * NEXT_TICK_S,
        )
    return cache


@router.get("/api/board/next-to-start")
async def get_next_to_start(request: Request) -> Dict[str, Any]:
    answer, age_seconds = await next_start_cache(request.app).get()
    return {**answer, "age_seconds": age_seconds}

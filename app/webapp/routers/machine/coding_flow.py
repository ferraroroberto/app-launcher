"""``GET /api/coding-flow``: how work moves from filed to merged, from the local event store.

``?bucket=&from=&to=`` as ``/api/progress`` takes them. ``refresh=true`` starts
a read of GitHub and the lane files in the background and answers from the
store at once. ``GET /api/coding-flow/issues`` pages the issues behind it. The
maths is :mod:`src.progress.flow`.
"""

from __future__ import annotations

from datetime import date
from typing import Any, Dict, Optional, Tuple

from fastapi import APIRouter, HTTPException, Query, Request

from app.webapp.route_pools import MISC_FILES, run_on
from src.progress import buckets
from src.progress.flow import refresh as flow_refresh
from src.progress.flow import report, timeline
from src.webapp_config import WebappConfig

router = APIRouter()


def _range(from_: Optional[str], to: Optional[str]) -> Tuple[date, date]:
    try:
        return buckets.parse_range(from_, to)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))


@router.get("/api/coding-flow")
async def get_coding_flow(
    request: Request,
    bucket: str = Query("day"),
    from_: Optional[str] = Query(None, alias="from"),
    to: Optional[str] = Query(None),
    refresh: bool = Query(False),
) -> Dict[str, Any]:
    if bucket not in buckets.BUCKETS:
        raise HTTPException(status_code=422, detail=f"bucket must be one of {list(buckets.BUCKETS)}")
    first, last = _range(from_, to)
    started = False
    if refresh:
        cfg: WebappConfig = request.app.state.webapp_config
        started = flow_refresh.start(cfg.fleet_config_dir, cfg.projects_dir, cfg.chief_managed_file)
    body = await run_on(MISC_FILES, report.read, bucket=bucket, first=first, last=last)
    body["refreshing"] = body["refreshing"] or started
    return body


@router.get("/api/coding-flow/issues")
async def get_coding_flow_issues(
    from_: Optional[str] = Query(None, alias="from"),
    to: Optional[str] = Query(None),
    outcome: Optional[str] = Query(None),
    repo: Optional[str] = Query(None),
    offset: int = Query(0, ge=0),
    limit: int = Query(25, ge=1, le=200),
) -> Dict[str, Any]:
    if outcome and outcome not in timeline.OUTCOMES:
        raise HTTPException(status_code=422, detail=f"outcome must be one of {list(timeline.OUTCOMES)}")
    first, last = _range(from_, to)
    return await run_on(
        MISC_FILES, report.read_issues,
        first=first, last=last, outcome=outcome, repo=repo, offset=offset, limit=limit,
    )

"""Screen time routes — the sheet's Send to task-os and its
By feature counts.

    GET  /api/screen-time/export   {configured, last_ok, last_error}
    POST /api/screen-time/export   send the last 7 days and today now; the
                                   answer's ``result.summary`` is the toast
    GET  /api/usage/features       uses per input feature over the last N days,
                                   one origin scope (default you)
    GET  /api/usage/voice-time     voice connector minutes over the last N days,
                                   in total, per vendor and per day

The minutes come from the vendored ``GET /api/usage/time``; the two export
routes only drive :mod:`src.usage.export`, the same code the ``usage-export``
CLI and the nightly Job run. The counts come from :mod:`src.usage.feature_counts`, the voice minutes from
:mod:`src.usage.voice_time` (times and vendors only, never the call log's text). A failed send answers with the
failure kind's status (409 not set up / category missing / no usage log, 503
task-os unreachable, 502 task-os refused) and a message fit for the sheet.
"""

from __future__ import annotations

import logging
import sqlite3
from datetime import timedelta
from typing import Any, Dict

from fastapi import APIRouter, HTTPException, Query, Request

from app.webapp.route_pools import MISC_FILES, SERVICE_CALLS, run_on
from src.usage import export as usage_export
from src.usage import voice_time
from src.usage.feature_counts import empty_feature_counts, feature_counts
from src.usage.origin import Scope
from src.usage.origin_log import open_scoped
from src.usage_log import MAX_TIME_DAYS, local_window
from src.webapp_config import WebappConfig

logger = logging.getLogger(__name__)

router = APIRouter()


@router.get("/api/screen-time/export")
async def export_status(request: Request) -> Dict[str, Any]:
    cfg: WebappConfig = request.app.state.webapp_config
    status = await run_on(MISC_FILES, usage_export.read_status)
    return {"configured": usage_export.is_configured(cfg), **status}


@router.post("/api/screen-time/export")
async def export_now(request: Request) -> Dict[str, Any]:
    cfg: WebappConfig = request.app.state.webapp_config
    try:
        result = await run_on(SERVICE_CALLS, usage_export.run_export, cfg)
    except usage_export.ExportError as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc))
    status = await run_on(MISC_FILES, usage_export.read_status)
    return {"result": result.to_dict(), "configured": True, **status}


def _read_feature_counts(days: int, scope: str) -> Dict[str, Any]:
    since, until = local_window(days)
    db_path = usage_export.default_db_path()
    exists = db_path.is_file()
    if not exists:
        # "No data yet" stays distinct from zero use, as in /api/usage/time.
        report = empty_feature_counts(since, until)
    else:
        conn = open_scoped(db_path, scope)
        try:
            report = feature_counts(conn, since, until)
        finally:
            conn.close()
    return {**report, "days": days, "scope": scope, "log_exists": exists}


def _read_voice_time(days: int) -> Dict[str, Any]:
    since, until = local_window(days)
    first = since.astimezone().date()
    day_list = [first + timedelta(days=i) for i in range(days)]
    path = usage_export.default_voice_log_path()
    report = voice_time.voice_time(voice_time.read_calls(path), day_list, until)
    return {**report, "days": days, "log_exists": path.is_file()}


@router.get("/api/usage/voice-time")
async def voice_use(days: int = Query(7, ge=1, le=MAX_TIME_DAYS)) -> Dict[str, Any]:
    try:
        return await run_on(MISC_FILES, _read_voice_time, days)
    except OSError as exc:
        logger.info("ℹ️ voice connector log: voice time unavailable (%s)", exc)
        raise HTTPException(status_code=503, detail="voice connector log unavailable") from exc


@router.get("/api/usage/features")
async def feature_use(
    days: int = Query(7, ge=1, le=MAX_TIME_DAYS), scope: Scope = "you"
) -> Dict[str, Any]:
    try:
        return await run_on(MISC_FILES, _read_feature_counts, days, scope)
    except sqlite3.Error as exc:
        logger.info("ℹ️ usage log: feature counts unavailable (%s)", exc)
        raise HTTPException(status_code=503, detail="usage log unavailable")

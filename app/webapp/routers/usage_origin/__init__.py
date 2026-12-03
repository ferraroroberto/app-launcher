"""The usage log's routes, with an origin on every event and every read.

    POST /api/usage/events    the vendored client's batch, stored with its origin
    GET  /api/usage/summary   one scope's views and taps (``scope``, default you)
    GET  /api/usage/time      one scope's foreground minutes (same default)
    GET  /api/usage/origins   the Usage sheet: each scope on its own

The first three answer in place of the vendored ``usage_router``'s, so they
must be mounted before it; their bodies are the vendored ones plus ``scope``.
Validation, storage and arithmetic stay the vendored module's. The origin is
decided by :mod:`src.usage.origin`.
"""

from __future__ import annotations

import logging
import sqlite3
from pathlib import Path
from typing import Any, Callable, Dict, Literal

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import JSONResponse

from app.webapp.route_pools import MISC_FILES, run_on
from src.usage.origin import Scope, request_origin
from src.usage.origin_log import OriginUsageLog, open_scoped
from src.usage.origin_report import origin_report
from src.usage_log import (
    MAX_BODY_BYTES,
    MAX_TIME_DAYS,
    PayloadError,
    foreground_time,
    local_window,
    parse_batch,
    summarize,
)

logger = logging.getLogger(__name__)

#: The breakdowns the time route drops for each ``by``, as the vendored one does.
_DROPPED = {"day": ("by_device", "by_view"), "device": ("by_view",), "view": ("by_device",)}
_UNAVAILABLE = "usage log unavailable"


def _empty_report(read: Callable[[sqlite3.Connection], Dict[str, Any]]) -> Dict[str, Any]:
    """``read`` over an empty table: "no data yet" without creating the file."""
    # must-use-exempt: an in-memory database, no file to open
    conn = sqlite3.connect(":memory:")
    try:
        conn.execute(
            "CREATE TABLE events (id INTEGER PRIMARY KEY, ts TEXT, session_id TEXT,"
            " kind TEXT, view_id TEXT, control_id TEXT, device_class TEXT, os_class TEXT)"
        )
        return read(conn)
    finally:
        conn.close()


def _scoped_report(
    db_path: Path, scope: str, read: Callable[[sqlite3.Connection], Dict[str, Any]]
) -> Dict[str, Any]:
    exists = db_path.is_file()
    if not exists:
        report = _empty_report(read)
    else:
        conn = open_scoped(db_path, scope)
        try:
            report = read(conn)
        finally:
            conn.close()
    return {**report, "scope": scope, "log_exists": exists}


async def _read(fn: Callable[..., Dict[str, Any]], *args: Any) -> Dict[str, Any]:
    try:
        return await run_on(MISC_FILES, fn, *args)
    except sqlite3.Error as exc:
        logger.info("ℹ️ usage log: report unavailable (%s)", exc)
        raise HTTPException(status_code=503, detail=_UNAVAILABLE)


def usage_origin_router(db_path: Path) -> APIRouter:
    """The routes over ``db_path``, behind the app's bearer-token middleware."""
    router = APIRouter(prefix="/api/usage")

    @router.post("/events")
    async def post_origin_events(request: Request) -> JSONResponse:
        declared = request.headers.get("content-length", "")
        too_large = declared.isdigit() and int(declared) > MAX_BODY_BYTES
        body = b"" if too_large else await request.body()
        if too_large or len(body) > MAX_BODY_BYTES:
            return JSONResponse({"detail": "batch too large"}, status_code=413)
        try:
            batch = parse_batch(body)
        except PayloadError as exc:
            return JSONResponse({"detail": str(exc)}, status_code=400)
        accepted = 0
        if batch.events:
            origin = request_origin(request, request.app.state.webapp_config.auth_token)
            try:
                accepted = await run_on(
                    MISC_FILES, OriginUsageLog(db_path, origin).record, batch)
            except sqlite3.Error as exc:
                logger.info(
                    "ℹ️ usage log: dropped %d event(s), database unavailable (%s)",
                    len(batch.events), exc,
                )
                return JSONResponse({"detail": _UNAVAILABLE}, status_code=503)
        return JSONResponse({"accepted": accepted, "rejected": batch.rejected})

    @router.get("/summary")
    async def get_scoped_summary(
        days: int = Query(30, ge=1, le=3650), scope: Scope = "you"
    ) -> Dict[str, Any]:
        return await _read(_scoped_report, db_path, scope, lambda conn: summarize(conn, days))

    @router.get("/time")
    async def get_scoped_time(
        days: int = Query(7, ge=1, le=MAX_TIME_DAYS),
        by: Literal["day", "device", "view"] = "day",
        scope: Scope = "you",
    ) -> Dict[str, Any]:
        since, until = local_window(days)
        report = await _read(
            _scoped_report, db_path, scope,
            lambda conn: foreground_time(conn, since, until, None))
        for key in _DROPPED[by]:
            del report[key]
            for row in report["days_series"]:
                del row[key]
        return {**report, "by": by}

    @router.get("/origins")
    async def get_origins(days: int = Query(30, ge=1, le=MAX_TIME_DAYS)) -> Dict[str, Any]:
        return await _read(origin_report, db_path, days)

    return router

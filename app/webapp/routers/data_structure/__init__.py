"""Settings > Data structure: ``GET /api/schema`` for the vendored viewer.

The vendored route runs in the default thread pool and takes a fixed list, so
this router calls its payload function per request, on :data:`MISC_FILES`,
over the configured databases. Structure only: the payload holds no row of
data and no path. Auth is the app-level ``BearerTokenMiddleware``.
"""

from __future__ import annotations

from typing import Any, Dict, List

from fastapi import APIRouter, Request, Response

from app.webapp.route_pools import MISC_FILES, run_on
from src.data_structure import parse_databases
from src.schema_routes import database_payload
from src.webapp_config import WebappConfig

router = APIRouter()


def _read(rows: list) -> List[Dict[str, Any]]:
    return [database_payload(database) for database in parse_databases(rows)]


@router.get("/api/schema")
async def get_schema(request: Request, response: Response) -> Dict[str, Any]:
    cfg: WebappConfig = request.app.state.webapp_config
    response.headers["Cache-Control"] = "no-store"
    return {"databases": await run_on(MISC_FILES, _read, cfg.data_structure)}

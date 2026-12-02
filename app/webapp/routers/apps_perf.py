"""The Apps tab's phone-speed results — read-only, from the perf ledger.

    GET /api/apps/perf     latest result and cold-ready trend per ledger app,
                           plus which registry row belongs to which app

The ledger is fleet-config's; :mod:`src.perf_ledger` reads it, and the cached
GitHub view (a memory read, never a ``gh`` call) says whether an over-budget
app's issue has closed since. A read from a visible page carries the Board's view
header, which asks the Board's single-flight, once-per-TTL refresh to fill that
cache, so the card does not wait for a Board to be opened. Nothing here writes.
"""

from __future__ import annotations

from typing import Any, Dict

from fastapi import APIRouter, Request
from starlette.concurrency import run_in_threadpool

from src import perf_ledger
from src.board import view_refresh
from src.clients import github as github_client
from src.registry import load_registry
from src.scanner import KIND_CLAUDE_CODE, KIND_TUNNEL

router = APIRouter()


def _report() -> Dict[str, Any]:
    report = perf_ledger.build_report(github=github_client.snapshot())
    # A tunnel row is not the app's own web row, and a Coding row is a
    # project, not a launchable app: neither is measured.
    rows: Dict[str, str] = {}
    for entry in load_registry().apps:
        if entry.kind in (KIND_CLAUDE_CODE, KIND_TUNNEL) or not entry.bat_path:
            continue
        app = perf_ledger.ledger_app_for(entry.bat_path, report["apps"])
        if app:
            rows[entry.id] = app
    report["rows"] = rows
    return report


@router.get("/api/apps/perf")
async def get_apps_perf(request: Request) -> Dict[str, Any]:
    if request.headers.get(view_refresh.VIEW_HEADER) == "1":
        view_refresh.on_view(request.app.state, request.app.state.webapp_config)
    return await run_in_threadpool(_report)

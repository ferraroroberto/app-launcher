"""``GET /api/package-sync``: every repo that pins a fleet package, and how far behind it is.

-> ``{packages: [{name, latest, error}], repos: [{id, name, package, pinned, latest, state, part,
auto_merge, settings_error, pr: {state, number, url, to, why}}], prs_read_at}``
(``?refresh=1`` reads the package sources again). Read only, and token-gated.

The pull requests come from the Board's GitHub cache, never from a search of this route's own.
A visible page sends the Board's view header, which starts that cache's once-per-TTL refresh.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict

from fastapi import APIRouter, Request

from app.webapp.route_pools import OUTBOUND, run_on
from src.board import view_refresh
from src.clients import github as github_client
from src.package_sync.listing import listing, rows
from src.webapp_config import WebappConfig

router = APIRouter()


def _read(cfg: WebappConfig, refresh: bool) -> Dict[str, Any]:
    pinned = rows(cfg.projects_dir, cfg.projects_ignore)
    return listing(
        pinned, Path(cfg.projects_dir), github_client.snapshot(), cfg.github_owner,
        github_client.PR_LIMIT, refresh,
    )


@router.get("/api/package-sync")
async def package_sync_list(request: Request, refresh: bool = False) -> Dict[str, Any]:
    """Every repo that pins a package, with its pin, the latest release and the bot's open PR."""
    cfg: WebappConfig = request.app.state.webapp_config
    if request.headers.get(view_refresh.VIEW_HEADER) == "1":
        view_refresh.on_view(request.app.state, cfg)
    return await run_on(OUTBOUND, _read, cfg, refresh)

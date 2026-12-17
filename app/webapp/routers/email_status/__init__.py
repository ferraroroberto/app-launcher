"""Whether the Chief may read email through folder-explorer.

    GET /api/email/status   {enabled, state, reason, base_url}

``enabled`` is the Settings switch (off by default). Off answers without
asking folder-explorer; on asks its search status once. Read-only: no mail is
fetched, stored or logged here (src/clients/folder_explorer.py).
"""

from __future__ import annotations

from typing import Any, Dict

from fastapi import APIRouter, Request

from app.webapp.route_pools import OUTBOUND, run_on
from src.clients import folder_explorer

router = APIRouter()


@router.get("/api/email/status")
async def email_status(request: Request) -> Dict[str, Any]:
    enabled = bool(request.app.state.webapp_config.email_enabled)
    return await run_on(OUTBOUND, folder_explorer.status, enabled)

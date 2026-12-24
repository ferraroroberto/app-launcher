"""Keep the Coding page's event store current: one incremental read an hour.

The lane files hold only recent dispatches and 30 days of gate runs, so what
the store has not copied in time is lost; that is why it runs with nobody
watching. Canonical instance only, so a gate webapp never calls GitHub.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import timedelta
from typing import Any

from app.webapp.route_pools import OUTBOUND, run_on
from src.progress.flow import refresh

logger = logging.getLogger(__name__)

REFRESH_EVERY = timedelta(hours=1)
# How often the store's age is checked; the first check waits one beat, clear of the boot.
CHECK_SECONDS = 300.0


async def tick_forever(app: Any) -> None:
    while True:
        await asyncio.sleep(CHECK_SECONDS)
        cfg = getattr(app.state, "webapp_config", None)
        if cfg is None:
            continue
        try:
            if await run_on(OUTBOUND, refresh.due, REFRESH_EVERY):
                refresh.start(cfg.fleet_config_dir, cfg.projects_dir, cfg.chief_managed_file)
        except Exception:  # noqa: BLE001 — one bad beat must not end the loop
            logger.exception("❌ coding flow beat failed")

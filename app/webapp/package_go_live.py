"""Every :data:`TICK_SECONDS` the canonical webapp takes merged runtime package bumps live.

Canonical instance only: a gate or worktree webapp never pulls, installs into or restarts the
checkouts it lists. The work is :mod:`src.package_sync.golive`.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from app.webapp.route_pools import PACKAGE_SYNC, run_on
from app.webapp.routers.machine.package_sync import go_live_beat

logger = logging.getLogger(__name__)

#: The update bot merges a few times a day; a quarter of an hour behind it is soon enough.
TICK_SECONDS = 900.0


async def tick_forever(app: Any) -> None:
    while True:
        await asyncio.sleep(TICK_SECONDS)
        cfg = getattr(app.state, "webapp_config", None)
        if cfg is None:
            continue
        try:
            await run_on(PACKAGE_SYNC, go_live_beat, cfg)
        except Exception:  # noqa: BLE001 -- one bad beat must not end the loop
            logger.exception("\u274c package go-live beat failed")

"""The tunnels' auto-off timer and the tunnel log's retention.

Every :data:`TICK_SECONDS` the canonical webapp switches off each tunnel whose
``until`` has passed (:func:`src.tunnels.expire_due`), logging an ``expired``
event, and once a day drops log events past their retention. The apps' trays
honour ``until`` themselves too, so a tunnel still closes on time while this
loop is not running; the loop makes the switch file and the log say so.

Canonical instance only: a gate or worktree webapp must never write a real
app's switch file.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import date
from typing import Any, Optional

from app.webapp.route_pools import MISC_FILES, run_on
from src import tunnels
from src.tunnels import events

logger = logging.getLogger(__name__)

#: A tunnel may outlive its time by at most this long in the switch file; the
#: app's own tray closes it within its 5 s beat regardless.
TICK_SECONDS = 30.0


async def tick_forever(app: Any) -> None:  # noqa: ARG001 — the canonical loops' common signature
    pruned_on: Optional[date] = None
    while True:
        try:
            await run_on(MISC_FILES, tunnels.expire_due)
            today = date.today()
            if pruned_on != today:
                await run_on(MISC_FILES, events.prune)
                pruned_on = today
        except Exception:  # noqa: BLE001 — one bad beat must not end the timer
            logger.exception("❌ tunnel expiry beat failed")
        await asyncio.sleep(TICK_SECONDS)

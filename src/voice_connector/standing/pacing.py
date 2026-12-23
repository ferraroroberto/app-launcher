"""How soon and how often ``wait_for_reply`` speaks while a session works.

Two keys of the ``voice_connector`` block, set in Settings › Security › Voice
connector. They are kept out of :class:`~src.voice_connector.standing.config.VoiceConnectorConfig`
on purpose: the tray restarts the connector when that changes, and these are
read on every wait instead, so a change applies to the next one.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Callable

from src.voice_connector.standing.config import bounded
from src.webapp_config import WebappConfig, load_webapp_config

logger = logging.getLogger(__name__)

#: A wait answers with new steps or text once it has run this long, in seconds.
HOLD_KEY = "reply_hold_s"
HOLD_DEFAULT_S = 3
HOLD_MIN_S = 1
HOLD_MAX_S = 15
#: With nothing new, "still working" is not said again sooner than this.
GAP_KEY = "update_gap_s"
GAP_DEFAULT_S = 20
GAP_MIN_S = 5
GAP_MAX_S = 120


@dataclass(frozen=True)
class Pacing:
    hold_s: int = HOLD_DEFAULT_S
    gap_s: int = GAP_DEFAULT_S


def parse(block: object) -> Pacing:
    """The pacing from the raw block; anything absent or malformed is the default."""
    block = block if isinstance(block, dict) else {}
    return Pacing(
        hold_s=bounded(block.get(HOLD_KEY), HOLD_MIN_S, HOLD_MAX_S, HOLD_DEFAULT_S),
        gap_s=bounded(block.get(GAP_KEY), GAP_MIN_S, GAP_MAX_S, GAP_DEFAULT_S),
    )


def live(load: Callable[[], WebappConfig] = load_webapp_config) -> Pacing:
    """The pacing as the config file holds it now."""
    try:
        return parse(load().voice_connector)
    except Exception as exc:  # noqa: BLE001 - a wait must answer whatever the file holds
        logger.warning(f"⚠️ voice connector: pacing not read, using the defaults: {exc}")
        return Pacing()

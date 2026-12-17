"""An app's tunnel switch file, ``webapp/tunnel_switch.json``.

The launcher is its only writer; the app's tray reads it every few seconds.
Its reading here matches the apps' own (``src/tunnel_switch.py`` in each):
only ``"on": true`` with no ``until``, or an ``until`` still ahead, is on. An
``until`` that cannot be read, or carries no UTC offset, is off.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Optional

from src._json_io import atomic_write_json, read_json_or

logger = logging.getLogger(__name__)


def read(path: Path) -> Optional[Dict[str, Any]]:
    """The switch file's object, or ``None`` when it is missing or unreadable."""
    return read_json_or(path, None, "tunnel switch", expect=dict)


def wanted(data: Optional[Dict[str, Any]], now: datetime) -> bool:
    if not data or data.get("on") is not True:
        return False
    until = data.get("until")
    if until is None:
        return True
    try:
        end = datetime.fromisoformat(str(until))
    except ValueError:
        return False
    return end.tzinfo is not None and now < end


def write(path: Path, *, on: bool, until: Optional[str], actor: str, now: datetime) -> None:
    payload = {
        "on": on,
        "until": until,
        "by": actor,
        "at": now.astimezone(timezone.utc).isoformat(timespec="seconds"),
    }
    # runtime-write-exempt: another app's switch file, a path its tray reads by contract
    atomic_write_json(path, payload)

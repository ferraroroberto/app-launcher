"""The armed window: the 12 hours after the owner arms the voice connector,
during which its write tools work.

The owner arms and disarms from Settings › Security › Voice connector, on a
passkey-gated route (``src/middleware/routes.py``); no connector tool can arm.
The window is one small JSON file under ``webapp/``, so it outlives a tray
restart, and both processes read it: the webapp to show the time left, the
connector before every write.

A missing, unreadable or malformed file reads as not armed: a write tool that
cannot establish the window refuses, never assumes it is open.
"""

from __future__ import annotations

import logging
import time
from pathlib import Path
from typing import Any, Callable, Dict, Optional

from src import runtime_files
from src._json_io import atomic_write_json, read_json_or

logger = logging.getLogger(__name__)

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
ARMED_FILE = PROJECT_ROOT / "webapp" / "voice-connector-armed.json"

#: How long one arming lasts, the same as a passkey unlock.
WINDOW_S = 12 * 3600

#: What a write tool answers outside the window, spoken as it is.
NOT_ARMED = (
    "The voice connector is not armed, so nothing was sent. Arm it from the "
    "launcher's Settings, under Voice connector."
)


def _path(path: Optional[Path]) -> Path:
    return Path(path) if path is not None else ARMED_FILE


def armed_until(path: Optional[Path] = None) -> Optional[float]:
    """The window's end as a Unix time, or ``None`` when no window was opened
    or the file cannot be read."""
    raw = read_json_or(_path(path), None, "voice connector armed window", expect=dict)
    if not isinstance(raw, dict):
        return None
    until = raw.get("armed_until")
    if isinstance(until, bool) or not isinstance(until, (int, float)):
        return None
    return float(until)


def seconds_left(path: Optional[Path] = None, *, now: Callable[[], float] = time.time) -> int:
    """Whole seconds the window stays open; ``0`` when it is closed."""
    until = armed_until(path)
    if until is None:
        return 0
    return max(0, int(until - now()))


def arm(path: Optional[Path] = None, *, now: Callable[[], float] = time.time) -> Dict[str, Any]:
    """Open a fresh 12-hour window; arming again restarts the clock."""
    target = _path(path)
    started = now()
    until = started + WINDOW_S
    runtime_files.make_dirs(target.parent)
    atomic_write_json(target, {"armed_at": started, "armed_until": until})
    logger.info(f"ℹ️ voice connector armed for {WINDOW_S // 3600} hours")
    return describe(target, now=now)


def disarm(path: Optional[Path] = None, *, now: Callable[[], float] = time.time) -> Dict[str, Any]:
    """Close the window at once."""
    target = _path(path)
    runtime_files.make_dirs(target.parent)
    atomic_write_json(target, {"armed_at": None, "armed_until": now()})
    logger.info("ℹ️ voice connector disarmed")
    return describe(target, now=now)


def describe(path: Optional[Path] = None, *, now: Callable[[], float] = time.time) -> Dict[str, Any]:
    """``{armed, seconds_left, armed_until}`` for Settings and ``status``."""
    until = armed_until(path)
    left = 0 if until is None else max(0, int(until - now()))
    return {"armed": left > 0, "seconds_left": left, "armed_until": until if left > 0 else None}


def left_words(seconds: int) -> str:
    """``"11 hours 40 minutes"``, ``"5 minutes"``, ``"under a minute"``."""
    minutes = seconds // 60
    if minutes < 1:
        return "under a minute"
    hours, minutes = divmod(minutes, 60)
    parts = []
    if hours:
        parts.append(f"{hours} hour{'s' if hours != 1 else ''}")
    if minutes:
        parts.append(f"{minutes} minute{'s' if minutes != 1 else ''}")
    return " ".join(parts)

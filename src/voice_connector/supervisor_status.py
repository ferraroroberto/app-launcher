"""What the tray's voice connector supervisor last did, for Settings to read.

The tray and the webapp are separate processes: the webapp can probe the
connector's port, but only the tray knows whether a start is pending, was
refused or ended in an exit. The tray writes one small JSON file each time
its supervisor changes state, and ``GET /api/voice-connector`` reads it so a
switched-on connector that is not listening says why.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Optional

from src import runtime_files
from src._json_io import atomic_write_json, read_json_or

logger = logging.getLogger(__name__)

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
STATUS_FILE = PROJECT_ROOT / "webapp" / "voice-connector-status.json"

OFF = "off"
INVALID = "invalid"
RUNNING = "running"
# A start found the port held, typically by the child just stopped; the
# supervisor starts the connector on the first beat that finds it free.
WAITING_FOR_PORT = "waiting-for-port"
# The child exited without being stopped; it is not restarted, so a crash
# cannot become a restart loop.
EXITED = "exited"
LAUNCH_FAILED = "launch-failed"
STOPPED = "stopped"
STATES = (OFF, INVALID, RUNNING, WAITING_FOR_PORT, EXITED, LAUNCH_FAILED, STOPPED)


def write(state: str, detail: str, path: Optional[Path] = None) -> None:
    """Record the supervisor's state; a failed write is logged, never raised,
    because the connector itself does not depend on it."""
    path = path or STATUS_FILE
    payload = {"state": state, "detail": detail, "at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
    try:
        runtime_files.make_dirs(path.parent)
        atomic_write_json(path, payload)
    except OSError as exc:
        logger.warning(f"⚠️ voice connector status not written: {exc.__class__.__name__}")


def read(path: Optional[Path] = None) -> Optional[Dict[str, Any]]:
    """The last recorded state, or ``None`` when there is none to trust."""
    path = path or STATUS_FILE
    raw = read_json_or(path, None, "voice connector status", expect=dict)
    if raw is None or raw.get("state") not in STATES:
        return None
    return {"state": raw["state"], "detail": str(raw.get("detail") or ""), "at": str(raw.get("at") or "")}

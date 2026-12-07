"""The sessions this launcher itself asked the session host to stop.

A session stopped from the launcher (Stop, Kill, a Restart's old session, the
chief stopping a lane) ends on purpose, and a hard kill never runs the agent's
end-of-session hook. Without this record the supervisor would take a killed
session for a crashed one. In-process only: the supervisor that reads it runs
in the same webapp that issues every stop.
"""

from __future__ import annotations

import threading
import time
from typing import Dict, Optional

# The longest a death is remembered; the supervisor forgets a dead session
# after the same span.
KEEP_SECONDS = 24 * 3600.0

_lock = threading.Lock()
_stopped: Dict[str, float] = {}


def note(session_id: str, now: Optional[float] = None) -> None:
    """Record that a stop was asked for ``session_id``."""
    moment = time.time() if now is None else now
    with _lock:
        for sid in [k for k, at in _stopped.items() if moment - at > KEEP_SECONDS]:
            del _stopped[sid]
        _stopped[session_id] = moment


def was_stopped(session_id: str) -> bool:
    with _lock:
        return session_id in _stopped

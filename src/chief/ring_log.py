"""How a chief ring's outcome reads in ``chief-doorbell.log``, and back out of it.

The doorbell (``app/webapp/chief_doorbell.py``) writes one line per ring and the health
light reads those lines. The words both sides rely on, and the plain reason a lost ring
carries, are declared here so they cannot drift.
"""

from __future__ import annotations

import re
from typing import Any, Dict, Optional

from src.clients.session import INPUT_DEFERRED

# The fallback wake names its reason in brackets; its skip line ("skip: rang within the
# last period") matches neither.
_WHO = r"chief (?:doorbell|fallback \(.*\))"
RANG = re.compile(_WHO + r" rang[ ,]")
RING_LOST = re.compile(_WHO + r" ring (?:not delivered|failed): ")
_WHY = re.compile(r" why=\[(?P<why>[^\]]*)\]")

HOST_OLDER = "the session host is older than the webapp: restart it"
NO_TURN = "typed, but the chief started no turn"
UNREADABLE = "typed, but the chief could not be read afterwards"

_BY_STATUS = {
    403: "the session host refused the call",
    404: "the session host no longer has the chief's session",
    409: "the chief is not accepting input",
    502: "the chief's terminal did not take the line",
    503: "the session host did not answer",
}
#: Statuses that say something about the chief or the connection, not the host's build.
_NOT_THE_BUILD = frozenset({409, 502, 503})


def _with_build(why: str, freshness: str) -> str:
    return f"{why}; {HOST_OLDER}" if freshness == "stale-relevant" else why


def refused_why(status: int, freshness: str) -> str:
    """The plain reason for a ring the session host refused or never answered."""
    why = _BY_STATUS.get(status, f"the session host answered with error {status}")
    return why if status in _NOT_THE_BUILD else _with_build(why, freshness)


def undelivered_why(body: Dict[str, Any], freshness: str) -> str:
    """The plain reason for a ring the session host took but did not see submitted."""
    if "submit_state" not in body or "delivered" not in body:
        return _with_build("the session host sent no delivery verdict", freshness)
    if body.get("reason") == INPUT_DEFERRED:
        return "typed, but still waiting for the chief to settle"
    return "typed, but the chief did not take the Enter"


def read_why(line: str) -> Optional[str]:
    """The plain reason on a lost ring's line, or ``None`` when it carries none."""
    found = _WHY.search(line)
    return found["why"] if found else None

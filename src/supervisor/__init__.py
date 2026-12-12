"""Supervise each moving part of a session, restart it once, then flag it.

A *part* is one piece a live session depends on: the session host, a channel
bot's plugin server, the hook relay, or a coding session that died without a
clean end. Each reports one state per tick:

* ``ok``: the probe confirmed it works.
* ``down``: the probe confirmed it does not.
* ``unknown``: the probe could not tell. It never counts as ``ok`` and never
  advances a part towards a restart or a flag.

:mod:`src.supervisor.engine` turns those states into at most one automatic
restart per incident and then a flag for the owner; a part with no restart
recipe (the session host, whose restart ends every live session) is only ever
flagged. :mod:`src.supervisor.incidents` publishes one chief mailbox event per
flagged incident. The lifespan loop that runs them is
``app.webapp.supervisor``.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, Optional, Tuple

OK = "ok"
DOWN = "down"
UNKNOWN = "unknown"
STATES = (OK, DOWN, UNKNOWN)


@dataclass(frozen=True)
class Probe:
    """One probe's answer: a state from :data:`STATES` and why.

    ``sessions`` names the hosted sessions the answer is about (``session_id``,
    ``repo``, ``label``, ``agent``), empty when it is about none in particular.
    """
    state: str
    reason: str = ""
    sessions: Tuple[Dict[str, str], ...] = ()


@dataclass(frozen=True)
class PartStatus:
    """What the Board and the mailbox see of one part after a tick.

    ``flag`` is the reason the owner is flagged, ``None`` while the part needs
    nobody. ``recover`` is the command the owner runs when the supervisor may
    not, empty when there is none to show. ``restart_session`` is the hosted
    session id a flagged part's Restart action resumes, empty when it has none.
    ``sessions`` is the probe's, carried into the part-down event.
    """
    id: str
    label: str
    state: str
    reason: str
    flag: Optional[str] = None
    recover: str = ""
    restart_session: str = ""
    sessions: Tuple[Dict[str, str], ...] = ()

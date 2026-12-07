"""The probes behind each supervised part.

* **Session host**: ``GET /healthz`` on its loopback port. A refused
  connection or an error answer is ``down``; a timeout is ``unknown``, since a
  host busy spawning a PTY answers late without being dead. It has no restart
  recipe here: restarting it ends every live session, so the owner runs
  :data:`SESSION_HOST_RECOVER` after reading the flag.
* **Channel plugin**: ``app.webapp.channel_heal`` already probes each running
  bot's plugin server, restarts it once and flags it. Its state is read, never
  acted on twice, so one bot is never restarted by two loops.
"""

from __future__ import annotations

from typing import Any, List

import requests

from src.clients import _loopback_http
from src.clients import session as session_client
from src.supervisor import DOWN, OK, UNKNOWN, PartStatus, Probe

SESSION_HOST_ID = "session-host"
SESSION_HOST_LABEL = "Session host"
SESSION_HOST_RECOVER = (
    r".venv\Scripts\python.exe -m src.launching.ps_script "
    r"scripts\restart-session-host.ps1 -Confirm"
)
CHANNEL_PREFIX = "channel-plugin:"
# A healthy host answers /healthz in milliseconds; a host past this is busy
# or wedged, which the probe cannot tell apart, so it reads as unknown.
_PROBE_TIMEOUT = 3.0


def probe_session_host(port: int) -> Probe:
    """The session host's state from one ``/healthz`` call. Blocking."""
    try:
        resp = _loopback_http.pooled_request(
            "GET", session_client.base_url(port) + "/healthz", timeout=_PROBE_TIMEOUT
        )
    except requests.Timeout:
        return Probe(UNKNOWN, f"no answer within {_PROBE_TIMEOUT:.0f}s")
    except requests.RequestException as exc:
        return Probe(DOWN, f"not reachable ({type(exc).__name__})")
    if resp.status_code != 200:
        return Probe(DOWN, f"answered HTTP {resp.status_code}")
    return Probe(OK, "answering")


def channel_plugin_statuses(heal_state: Any) -> List[PartStatus]:
    """One status per bot ``channel_heal`` is tracking, flagged or not.

    A bot it is not tracking is either healthy or not running, so it gets no
    row; ``None`` (the heal loop not started in this process) gives none.
    """
    if heal_state is None:
        return []
    out: List[PartStatus] = []
    tracked = set(heal_state.degraded_since) | set(heal_state.restarted_at) | set(heal_state.flagged)
    for profile_id in sorted(tracked):
        flag = heal_state.flagged.get(profile_id)
        if flag:
            reason = flag
        elif profile_id in heal_state.restarted_at:
            reason = "restarted once automatically; waiting for its plugin server"
        else:
            reason = "plugin server missing; restarted once if it stays missing"
        out.append(PartStatus(
            id=CHANNEL_PREFIX + profile_id,
            label=f"Channel bot {profile_id}: plugin server",
            state=DOWN,
            reason=reason,
            flag=flag,
        ))
    return out

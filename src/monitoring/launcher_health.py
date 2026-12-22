"""The launcher's own health behind the page header's health light.

Three facts, read in the background and served from memory with the CPU reading
(``GET /api/system/load``), so the light costs no request of its own:

* **session host**: one ``/healthz`` probe;
* **last forced restart**: the tray's newest record (:mod:`src.monitoring.heal_incidents`);
* **chief doorbell**: the rings of the last hour, from ``chief-doorbell.log``, which
  outlives a webapp restart.

The level is ``danger`` while the session host does not answer, ``attention`` after a
forced restart or a failed ring in the last hour, ``unknown`` when neither holds but a
fact could not be read, and ``ok`` only when all three were read and are fine. The
webapp cannot report its own outage: the page turns the light red when its poll gets
no answer.
"""

from __future__ import annotations

import logging
import re
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from src.monitoring import heal_incidents, log_window
from src.supervisor import DOWN, OK, Probe
from src.supervisor.parts import probe_session_host

logger = logging.getLogger(__name__)

RECENT = timedelta(hours=1)
DOORBELL_LOG_NAME = "chief-doorbell.log"
#: An hour of doorbell lines is a few KB; the cap keeps a read cheap on a log that never rolls.
LOG_TAIL_BYTES = 256 * 1024

# The two lines ``app.webapp.chief_doorbell.ring`` writes. The fallback wake names its
# reason in brackets; its skip line ("skip: rang within the last period") matches neither.
_RANG = re.compile(r"chief (?:doorbell|fallback \(.*\)) rang \(")
_RING_FAILED = re.compile(r"chief (?:doorbell|fallback \(.*\)) ring failed: ")


def restart_fact(now: datetime, secrets: List[str]) -> Dict[str, Any]:
    """The newest forced restart: ``none``, ``recent``, ``old`` or ``unknown``. ``now`` is aware."""
    try:
        rows = heal_incidents.load()
    except heal_incidents.UnreadableStore as exc:
        logger.debug("launcher health: %s", exc)
        return {"state": "unknown"}
    if not rows:
        return {"state": "none"}
    fact = {"cause": log_window.redact(rows[0].cause_text, secrets), "outcome": rows[0].outcome}
    try:
        at = datetime.fromisoformat(rows[0].at).astimezone()
    except (TypeError, ValueError):
        # An unstamped record may be from this hour, so it is not called old.
        return {"state": "unknown", **fact}
    return {"state": "recent" if now - at <= RECENT else "old",
            "at": at.isoformat(timespec="seconds"), **fact}


def _last_hour(log: Path, now: datetime) -> Tuple[List[Tuple[datetime, str]], bool]:
    """The dated lines of the last hour, and whether the read reaches back that far."""
    whole = log.stat().st_size <= LOG_TAIL_BYTES
    dated = [(at, line) for line in log_window.tail(log, LOG_TAIL_BYTES)
             if (at := log_window.line_time(line))]
    start = now - RECENT
    reaches = whole or bool(dated and dated[0][0] < start)
    return [(at, line) for at, line in dated if at >= start], reaches


def doorbell_fact(log: Path, switched_on: bool, now: datetime) -> Dict[str, Any]:
    """The last hour's rings: ``ok``, ``failing``, ``off`` or ``unknown``. ``now`` is naive
    local, the clock the log's stamps use."""
    try:
        lines, whole_hour = _last_hour(log, now)
    except OSError as exc:
        if not switched_on:
            return {"state": "off"}
        logger.debug("launcher health: doorbell log unreadable (%s)", type(exc).__name__)
        return {"state": "unknown"}
    failed = [at for at, line in lines if _RING_FAILED.search(line)]
    rings = len(failed) + sum(1 for _, line in lines if _RANG.search(line))
    if failed:
        return {"state": "failing", "failed": len(failed), "rings": rings,
                "last_failed_at": max(failed).astimezone().isoformat(timespec="seconds")}
    if not switched_on:
        return {"state": "off"}
    return {"state": "ok" if whole_hour else "unknown", "failed": 0, "rings": rings}


def level(host: Dict[str, Any], restart: Dict[str, Any], doorbell: Dict[str, Any]) -> str:
    """The light's level over the three facts, the worst first."""
    if host["state"] == DOWN:
        return "danger"
    if restart["state"] == "recent" or doorbell["state"] == "failing":
        return "attention"
    if host["state"] != OK or "unknown" in (restart["state"], doorbell["state"]):
        return "unknown"
    return "ok"


def read(
    cfg: Any,
    *,
    probe: Callable[[int], Probe] = probe_session_host,
    now: Optional[datetime] = None,
) -> Dict[str, Any]:
    """All three facts and their level. Blocking: a worker thread runs it."""
    now = now or datetime.now().astimezone()
    found = probe(cfg.session_host_port)
    host = {"state": found.state, "detail": found.reason}
    restart = restart_fact(now, log_window.configured_secrets(cfg))
    # The fallback wake rings the same line under its own setting.
    switched_on = bool(getattr(cfg, "chief_doorbell", False) or getattr(cfg, "chief_fallback_minutes", 0))
    doorbell = doorbell_fact(
        log_window.LOG_DIR / DOORBELL_LOG_NAME, switched_on, now.astimezone().replace(tzinfo=None))
    return {"level": level(host, restart, doorbell), "why": None,
            "session_host": host, "restart": restart, "doorbell": doorbell}

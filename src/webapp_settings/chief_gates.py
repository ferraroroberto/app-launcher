"""Where the fleet's gates may run: the mode, the gate hosts and this PC's limit.

fleet-config's gate helper reads all three from
``GET /api/board/chief/settings``; the app runs no gate itself. The defaults are
the helper's own behaviour with nothing stored: every gate runs on this PC, two
at once. A host's SSH destination lives only in the gitignored
``config/webapp_config.json``, or in this PC's ``MAC_PREMERGE_HOST`` for the
host ``mac``, whose address is never served.
"""

from __future__ import annotations

import logging
import os
import re
from typing import Any, Dict, List, Optional

from src.webapp_settings.chief_timings import ChiefTiming

logger = logging.getLogger(__name__)

# Off: every gate runs here. When busy: a gate that would wait for a local slot
# goes to a free host. Always: a host is preferred.
GATE_MODES = ("off", "when-busy", "always")
CHIEF_GATES: Dict[str, ChiefTiming] = {
    "gate_max_local": ChiefTiming(2, 1, 10, "gates"),
}
MAX_GATE_HOSTS = 8
# The gate runner reads the same variable for its alias ``mac``.
MAC_ALIAS = "mac"
MAC_HOST_ENV = "MAC_PREMERGE_HOST"

_ALIAS = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,31}")
# ``user@host`` or an ssh config name. No leading "-", so ssh never reads it as an option.
_DESTINATION = re.compile(r"(?!-)[A-Za-z0-9._@-]{1,200}")


def checked_hosts(value: Any) -> List[Dict[str, str]]:
    """``value`` as a list of ``{alias, destination}``; ValueError when any row is unusable."""
    if not isinstance(value, list):
        raise ValueError("gate_hosts must be a list")
    if len(value) > MAX_GATE_HOSTS:
        raise ValueError(f"at most {MAX_GATE_HOSTS} gate hosts")
    hosts: List[Dict[str, str]] = []
    for row in value:
        if not isinstance(row, dict):
            raise ValueError("each gate host needs an alias and an SSH destination")
        alias = str(row.get("alias") or "").strip()
        destination = str(row.get("destination") or "").strip()
        if not _ALIAS.fullmatch(alias):
            raise ValueError("an alias is 1 to 32 letters, digits, dots, dashes or underscores")
        if alias.lower() == "local":
            raise ValueError('the alias "local" means this PC')
        if not _DESTINATION.fullmatch(destination):
            raise ValueError("an SSH destination is user@host or an SSH config name, with no spaces")
        if any(h["alias"].lower() == alias.lower() for h in hosts):
            raise ValueError(f"the alias {alias} is used twice")
        hosts.append({"alias": alias, "destination": destination})
    return hosts


def load_gate_hosts(raw: dict) -> List[Dict[str, str]]:
    """``gate_hosts`` as authored; an unusable row is dropped, never the whole list."""
    rows = raw.get("gate_hosts")
    hosts: List[Dict[str, str]] = []
    for row in rows if isinstance(rows, list) else []:
        try:
            hosts = checked_hosts([*hosts, row])
        except ValueError as exc:
            logger.warning("⚠️ gate host row ignored: %s", exc)
    return hosts


def env_gate_hosts(hosts: List[Dict[str, str]]) -> List[Dict[str, str]]:
    """The hosts this PC knows from its environment and no saved row names: alias and source only."""
    destination = os.environ.get(MAC_HOST_ENV, "").strip()
    if not _DESTINATION.fullmatch(destination) or any(h["alias"].lower() == MAC_ALIAS for h in hosts):
        return []
    return [{"alias": MAC_ALIAS, "source": MAC_HOST_ENV}]


def gate_destination(alias: str, hosts: List[Dict[str, str]]) -> Optional[str]:
    """Where a listed alias points: a saved row, else the environment's ``mac``; None for neither."""
    for host in hosts:
        if host["alias"] == alias:
            return host["destination"]
    if any(h["alias"] == alias for h in env_gate_hosts(hosts)):
        return os.environ[MAC_HOST_ENV].strip()
    return None


def load_gate_mode(raw: dict) -> str:
    """``gate_remote_mode``; anything unrecognised is off, so no gate leaves this PC by accident."""
    value = raw.get("gate_remote_mode")
    return value if value in GATE_MODES else "off"


def load_gate_max_local(raw: dict) -> int:
    """``gate_max_local``; an absent or out-of-range value is the default."""
    spec = CHIEF_GATES["gate_max_local"]
    value = raw.get("gate_max_local")
    if type(value) is int and spec.minimum <= value <= spec.maximum:
        return value
    return spec.default


def chief_gates_payload(cfg: Any) -> Dict[str, Any]:
    """The gate settings as stored, keyed by setting name."""
    return {
        "gate_remote_mode": cfg.gate_remote_mode,
        "gate_hosts": [dict(host) for host in cfg.gate_hosts],
        "gate_env_hosts": env_gate_hosts(cfg.gate_hosts),
        "gate_max_local": cfg.gate_max_local,
    }

"""What Settings › Security › Voice connector shows and switches.

The switches are the ``enabled`` flag and the per-vendor flags of the
``voice_connector`` block in ``config/webapp_config.json``; the tray follows
that block (``app/tray/voice_connector.py``), so a switch is a config write,
never a process signal. Whether the connector is listening is read from its
port, never assumed from the switch.

Each vendor's URL is built from the gitignored ``webapp/cloudflared.yml``: the
ingress hostname routed to the connector's port. Nothing in the repo names it.
"""

from __future__ import annotations

import logging
import socket
import time
from pathlib import Path
from typing import Any, Callable, Dict, Optional

import yaml

from src.voice_connector.call_log import CallLog
from src.voice_connector.config import VENDORS, VoiceConnectorConfig, parse

logger = logging.getLogger(__name__)

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
TUNNEL_CONFIG = PROJECT_ROOT / "webapp" / "cloudflared.yml"

VENDOR_LABELS = {"claude": "Claude", "grok": "Grok", "chatgpt": "ChatGPT", "gemini": "Gemini"}
MASTER = "master"
#: Calls shown under the switches.
RECENT_CALLS = 20
#: How long a master switch waits for the listener to follow: the tray reads
#: the switches every 2 s and uvicorn starts or stops in about a second.
CONFIRM_SECONDS = 8.0
CONFIRM_POLL_SECONDS = 0.5


class SwitchError(Exception):
    """A switch request that cannot be carried out; ``status`` is its HTTP code."""

    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status


def listening(port: Optional[int]) -> Optional[bool]:
    """Whether something accepts connections on the connector's loopback
    port; ``None`` when no port is configured."""
    if port is None:
        return None
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.5):
            return True
    except OSError:
        return False


def public_host(port: Optional[int], tunnel_config: Path = TUNNEL_CONFIG) -> Optional[str]:
    """The tunnel hostname routed to ``port``, or ``None`` when none is."""
    if port is None or not tunnel_config.exists():
        return None
    try:
        data = yaml.safe_load(tunnel_config.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError) as exc:
        logger.warning(f"⚠️ voice connector: could not read the tunnel config: {exc}")
        return None
    for entry in data.get("ingress") or [] if isinstance(data, dict) else []:
        if not isinstance(entry, dict) or not entry.get("hostname"):
            continue
        service = str(entry.get("service") or "").rstrip("/")
        if service.endswith(f":{port}"):
            return str(entry["hostname"]).strip()
    return None


def _state(cfg: VoiceConnectorConfig, up: Optional[bool]) -> str:
    """``on`` / ``off`` from the port, ``unknown`` with no port to read."""
    if up is None:
        return "off" if not cfg.enabled else "unknown"
    return "on" if up else "off"


def describe(
    block: Any,
    *,
    call_log: Optional[CallLog] = None,
    probe: Callable[[Optional[int]], Optional[bool]] = listening,
    host: Callable[[Optional[int]], Optional[str]] = public_host,
) -> Dict[str, Any]:
    """The sheet's whole state, for ``GET /api/voice-connector``."""
    cfg = parse(block)
    hostname = host(cfg.port)
    up = probe(cfg.port)
    calls = (call_log or CallLog()).recent(RECENT_CALLS)
    return {
        "enabled": cfg.enabled,
        "state": _state(cfg, up),
        "problems": cfg.problems() if cfg.enabled else [],
        "vendors": [
            {
                "id": vendor,
                "label": VENDOR_LABELS[vendor],
                "on": vendor in cfg.vendors,
                "url": f"https://{hostname}/{vendor}/mcp" if hostname else None,
            }
            for vendor in VENDORS
        ],
        "calls": calls,
        "calls_readable": calls is not None,
    }


def switched(block: Any, target: str, on: bool) -> Dict[str, Any]:
    """``block`` with one switch moved; the other keys stay as they are."""
    patched = dict(block) if isinstance(block, dict) else {}
    if target == MASTER:
        patched["enabled"] = on
        return patched
    if target not in VENDORS:
        raise SwitchError(404, f"no voice connector switch {target!r}")
    vendors = patched.get("vendors")
    patched["vendors"] = {**(vendors if isinstance(vendors, dict) else {}), target: on}
    return patched


def confirm(
    block: Any,
    *,
    probe: Callable[[Optional[int]], Optional[bool]] = listening,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
) -> bool:
    """Wait for the listener to match the master switch; whether it did."""
    cfg = parse(block)
    want = cfg.enabled and not cfg.problems()
    deadline = clock() + CONFIRM_SECONDS
    while True:
        if probe(cfg.port) is want:
            return True
        if clock() >= deadline:
            return False
        sleep(CONFIRM_POLL_SECONDS)


def apply(
    block: Any,
    target: str,
    on: bool,
    save: Callable[[Dict[str, Any]], None],
    *,
    wait: Optional[Callable[[Dict[str, Any]], bool]] = None,
) -> Dict[str, Any]:
    """Move one switch, save it, and for the master switch wait for the
    listener to follow. ``confirmed`` is ``None`` for a vendor switch: the
    connector restarts on its own beat and the sheet's next read shows it."""
    patched = switched(block, target, on)
    save(patched)
    logger.info(f"ℹ️ voice connector switch {target} set {'on' if on else 'off'}")
    confirmed: Optional[bool] = (wait or confirm)(patched) if target == MASTER else None
    if confirmed is False:
        logger.warning(f"⚠️ voice connector: master switch {'on' if on else 'off'} but its port does not match yet")
    return {"target": target, "on": on, "confirmed": confirmed, "problems": parse(patched).problems() if on else []}

"""What Settings › Security › Voice connector shows, switches and edits.

The switches are the ``enabled`` flag, the per-vendor flags, the
per-app-domain flags (``domains``, one per app that publishes a capability
manifest, :mod:`.app_capabilities`) and the proactive update kinds
(``notify``, :mod:`.notices`) and Send to Telegram's
(``telegram``, :mod:`.telegram_chats`) of the
``voice_connector`` block in ``config/webapp_config.json``; the setup fields
(:data:`FIELDS`) are the block's other keys. The tray follows that block
(``app/tray/voice_connector.py``), so a switch or an edit is a config write,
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
from typing import Any, Callable, Dict, List, Optional

import yaml

from src.voice_connector.guard.call_log import CallLog, summary
from src.voice_connector.standing import config as vc_config
from src.voice_connector.standing import pacing, supervisor_status, telegram_chats
from src.voice_connector.standing.config import (
    NOTIFY_KINDS,
    VENDORS,
    VoiceConnectorConfig,
    parse,
)
from src.voice_connector.tooling.app_capabilities import Domain, discover_fleet

logger = logging.getLogger(__name__)

PROJECT_ROOT = Path(__file__).resolve().parents[3]
TUNNEL_CONFIG = PROJECT_ROOT / "webapp" / "cloudflared.yml"

VENDOR_LABELS = {"claude": "Claude", "grok": "Grok", "chatgpt": "ChatGPT", "gemini": "Gemini"}
MASTER = "master"
#: A domain switch's target is this prefix and the domain name: ``domain:home``.
DOMAIN_PREFIX = "domain:"
#: A proactive update kind's switch target: ``notify:turn_ended``.
NOTIFY_PREFIX = "notify:"
#: The Send to Telegram master switch, and one chat's: ``telegram:coding-alerts``.
TELEGRAM = "telegram"
TELEGRAM_PREFIX = "telegram:"
#: How Settings names each update kind.
NOTIFY_LABELS = {
    "turn_ended": "A session finished",
    "message": "A question or owner check for you",
    "action": "A lane waits for your yes",
}
#: Calls shown under the switches.
RECENT_CALLS = 20
#: How long a master switch waits for the listener to follow: the tray reads
#: the switches every 2 s and uvicorn starts or stops in about a second.
CONFIRM_SECONDS = 8.0
CONFIRM_POLL_SECONDS = 0.5
# A setup text value longer than this is not a domain, a tag or an address.
_TEXT_CAP = 200

#: The setup fields Settings edits: key -> (kind, low, high). Text and
#: switch fields carry no bounds.
FIELDS = {
    "port": ("int", 1024, 65535),
    "access_team_domain": ("text", None, None),
    "access_audience": ("text", None, None),
    "owner_email": ("email", None, None),
    "reply_timeout_s": ("int", vc_config.REPLY_TIMEOUT_MIN_S, vc_config.REPLY_TIMEOUT_MAX_S),
    "log_retention_days": ("int", vc_config.LOG_RETENTION_MIN_DAYS, vc_config.LOG_RETENTION_MAX_DAYS),
    "show_steps": ("bool", None, None),
    pacing.HOLD_KEY: ("int", pacing.HOLD_MIN_S, pacing.HOLD_MAX_S),
    pacing.GAP_KEY: ("int", pacing.GAP_MIN_S, pacing.GAP_MAX_S),
}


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


def mask_secret(value: str) -> str:
    """``***`` for a value that is set, empty for one that is not."""
    return "***" if value else ""


def mask_email(address: str) -> str:
    """``r***@example.test``: the first letter and the domain, enough to tell
    which account is set."""
    if not address:
        return ""
    local, at, domain = address.partition("@")
    return f"{local[:1]}***@{domain}" if at and local else "***"


def describe(
    block: Any,
    *,
    call_log: Optional[CallLog] = None,
    probe: Callable[[Optional[int]], Optional[bool]] = listening,
    host: Callable[[Optional[int]], Optional[str]] = public_host,
    discover: Callable[[], List[Domain]] = discover_fleet,
    supervisor: Callable[[], Optional[Dict[str, Any]]] = supervisor_status.read,
    reveal_identity: bool = True,
) -> Dict[str, Any]:
    """The sheet's whole state, for ``GET /api/voice-connector``.

    ``reveal_identity`` False masks the owner account and the Access audience:
    a caller who could not edit them has no need to read them."""
    cfg = parse(block)
    pace = pacing.parse(block)
    declared = discover()
    hostname = host(cfg.port)
    up = probe(cfg.port)
    log = call_log or CallLog(retention_days=cfg.log_retention_days)
    calls = log.recent(RECENT_CALLS)
    return {
        "enabled": cfg.enabled,
        "state": _state(cfg, up),
        "problems": cfg.problems() if cfg.enabled else [],
        # What the tray's supervisor last did, so a switched-on connector that
        # is not listening can say whether it is starting, waiting for its
        # port or stopped after exiting on its own.
        "supervisor": supervisor(),
        "vendors": [
            {
                "id": vendor,
                "label": VENDOR_LABELS[vendor],
                "on": vendor in cfg.vendors,
                "url": f"https://{hostname}/{vendor}/mcp" if hostname else None,
            }
            for vendor in VENDORS
        ],
        # Every app that publishes a manifest, and whether voice may reach it.
        "domains": [
            {"id": d.name, "summary": d.summary, "app": d.repo, "on": d.name in cfg.domains}
            for d in declared
        ],
        # The update kinds a voice session hears about before it asks.
        "notify": [{"id": kind, "label": NOTIFY_LABELS[kind], "on": kind in cfg.notify} for kind in NOTIFY_KINDS],
        # The text of each exchange stays in the file on this PC.
        "calls": [summary(c) for c in calls] if calls is not None else None,
        "calls_readable": calls is not None,
        "settings_masked": not reveal_identity,
        "settings": {
            "port": cfg.port,
            "access_team_domain": cfg.team_domain,
            "access_audience": cfg.audience if reveal_identity else mask_secret(cfg.audience),
            "owner_email": cfg.owner_email if reveal_identity else mask_email(cfg.owner_email),
            "reply_timeout_s": cfg.reply_timeout_s,
            "log_retention_days": cfg.log_retention_days,
            "show_steps": cfg.show_steps,
            pacing.HOLD_KEY: pace.hold_s,
            pacing.GAP_KEY: pace.gap_s,
        },
        "limits": {key: {"min": low, "max": high} for key, (kind, low, high) in FIELDS.items() if kind == "int"},
    }


def switched(block: Any, target: str, on: bool) -> Dict[str, Any]:
    """``block`` with one switch moved; the other keys stay as they are."""
    patched = dict(block) if isinstance(block, dict) else {}
    if target == MASTER:
        patched["enabled"] = on
        return patched
    if target.startswith(NOTIFY_PREFIX):
        kind = target[len(NOTIFY_PREFIX):]
        if kind not in NOTIFY_KINDS:
            raise SwitchError(404, f"no voice connector switch {target!r}")
        flags = patched.get("notify")
        patched["notify"] = {**(flags if isinstance(flags, dict) else {}), kind: on}
        return patched
    if target == TELEGRAM:
        return telegram_chats.switched(patched, None, on)
    if target.startswith(TELEGRAM_PREFIX):
        key = target[len(TELEGRAM_PREFIX):]
        if not key or len(key) > _TEXT_CAP or telegram_chats.chat_key(key) != key:
            raise SwitchError(404, f"no voice connector switch {target!r}")
        return telegram_chats.switched(patched, key, on)
    if target.startswith(DOMAIN_PREFIX):
        name = target[len(DOMAIN_PREFIX):]
        if not vc_config.DOMAIN_NAME.match(name):
            raise SwitchError(404, f"no voice connector switch {target!r}")
        domains = patched.get("domains")
        patched["domains"] = {**(domains if isinstance(domains, dict) else {}), name: on}
        return patched
    if target not in VENDORS:
        raise SwitchError(404, f"no voice connector switch {target!r}")
    vendors = patched.get("vendors")
    patched["vendors"] = {**(vendors if isinstance(vendors, dict) else {}), target: on}
    return patched


def edited(block: Any, key: str, value: Any) -> Dict[str, Any]:
    """``block`` with one setup field set; a value out of bounds or of the
    wrong kind is refused, never clamped, so the sheet shows what was saved."""
    if key not in FIELDS:
        raise SwitchError(404, f"no voice connector setting {key!r}")
    kind, low, high = FIELDS[key]
    if kind == "int":
        if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
            raise SwitchError(422, f"{key} must be a whole number from {low} to {high}")
        stored: Any = value
    elif kind == "bool":
        if not isinstance(value, bool):
            raise SwitchError(422, f"{key} must be true or false")
        stored = value
    else:
        if not isinstance(value, str):
            raise SwitchError(422, f"{key} must be text")
        stored = value.strip()
        if len(stored) > _TEXT_CAP:
            raise SwitchError(422, f"{key} is longer than {_TEXT_CAP} characters")
        if kind == "email" and stored and "@" not in stored:
            raise SwitchError(422, f"{key} must be an email address")
    patched = dict(block) if isinstance(block, dict) else {}
    patched[key] = stored
    return patched


def save_setting(block: Any, key: str, value: Any, save: Callable[[Dict[str, Any]], None]) -> Dict[str, Any]:
    """Set one setup field and save the block; the tray restarts a running
    connector with it within seconds."""
    patched = edited(block, key, value)
    save(patched)
    logger.info(f"ℹ️ voice connector setting {key} changed")
    cfg = parse(patched)
    return {"key": key, "value": patched[key], "problems": cfg.problems() if cfg.enabled else []}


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
    listener to follow. ``confirmed`` is ``None`` for any other switch: a
    vendor, domain or update switch restarts the connector on its own beat and
    the sheet's next read shows it; a Telegram one applies to the next send."""
    patched = switched(block, target, on)
    save(patched)
    logger.info(f"ℹ️ voice connector switch {target} set {'on' if on else 'off'}")
    confirmed: Optional[bool] = (wait or confirm)(patched) if target == MASTER else None
    if confirmed is False:
        logger.warning(f"⚠️ voice connector: master switch {'on' if on else 'off'} but its port does not match yet")
    return {"target": target, "on": on, "confirmed": confirmed, "problems": parse(patched).problems() if on else []}

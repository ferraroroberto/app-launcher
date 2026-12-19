"""The ``voice_connector`` block of ``config/webapp_config.json``, read into a
typed, off-by-default config.

Only the literal ``true`` switches anything on: a typo or a string ``"yes"``
leaves the connector, or a vendor, off. The one exception is ``show_steps``,
on unless it is literally ``false``.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import FrozenSet, List, Optional

#: The vendor paths the connector can serve, ``/<vendor>/mcp`` each.
VENDORS = ("claude", "grok", "chatgpt", "gemini")

#: The longest any voice tool call runs, a send's wait for a booting session
#: included. A vendor's voice app gives up on a tool call after about 50 s and
#: speaks nothing from it (an owner trial lost a 56 s ``send_message``), so
#: this keeps 10 s for the network and the vendor's own overhead.
CALL_BUDGET_S = 40
#: While a session works and steps are on, a wait answers after this long with
#: the steps so far: the assistant can only speak when a call returns.
STEP_SLICE_S = 12
#: How long the connector waits for a session's reply, by default and within
#: bounds; never past :data:`CALL_BUDGET_S`.
REPLY_TIMEOUT_DEFAULT_S = CALL_BUDGET_S
REPLY_TIMEOUT_MIN_S = 5
REPLY_TIMEOUT_MAX_S = CALL_BUDGET_S
#: How many days the call log keeps a call, by default and within bounds.
LOG_RETENTION_DEFAULT_DAYS = 30
LOG_RETENTION_MIN_DAYS = 1
LOG_RETENTION_MAX_DAYS = 365
#: An app domain's name, as its ``.fleet.toml`` declares it and its tools carry it.
DOMAIN_NAME = re.compile(r"^[a-z][a-z0-9]{0,15}$")
#: The update kinds the owner can switch on for proactive notices
#: (``voice_connector.notify``): a session's turn or the session ended, a new
#: question or owner check for the owner, a permission or plan prompt a lane
#: waits on before it acts.
NOTIFY_KINDS = ("turn_ended", "message", "action")


@dataclass(frozen=True)
class VoiceConnectorConfig:
    """What the listener and the tray need to know about the connector."""

    enabled: bool = False
    vendors: FrozenSet[str] = field(default_factory=frozenset)
    port: Optional[int] = None
    # The Cloudflare Access team domain, e.g. ``<team>.cloudflareaccess.com``.
    team_domain: str = ""
    # The Access application's audience tag.
    audience: str = ""
    # The only identity whose token is accepted.
    owner_email: str = ""
    # How long send_message and wait_for_reply wait for a session's reply.
    reply_timeout_s: int = REPLY_TIMEOUT_DEFAULT_S
    # How many days a call stays in the call log.
    log_retention_days: int = LOG_RETENTION_DEFAULT_DAYS
    # Whether replies and waits also carry the session's status steps. On unless
    # the owner set it to false: a voice app only hears progress through them.
    show_steps: bool = True
    # The app domains the owner switched on (``voice_connector.domains``); the
    # tray restarts the connector when this changes, as for every field here.
    domains: FrozenSet[str] = field(default_factory=frozenset)
    # The proactive notice kinds switched on (``voice_connector.notify``).
    notify: FrozenSet[str] = field(default_factory=frozenset)

    @property
    def issuer(self) -> str:
        return f"https://{self.team_domain}"

    @property
    def certs_url(self) -> str:
        return f"https://{self.team_domain}/cdn-cgi/access/certs"

    def problems(self) -> List[str]:
        """Why an enabled connector cannot start; empty when it can."""
        found = []
        if self.port is None:
            found.append("voice_connector.port is not set")
        if not self.team_domain:
            found.append("voice_connector.access_team_domain is not set")
        if not self.audience:
            found.append("voice_connector.access_audience is not set")
        if not self.owner_email:
            found.append("voice_connector.owner_email is not set")
        if not self.vendors:
            found.append("no vendor is switched on in voice_connector.vendors")
        return found


def _team_domain(value: object) -> str:
    text = str(value or "").strip()
    for prefix in ("https://", "http://"):
        if text.lower().startswith(prefix):
            text = text[len(prefix):]
    return text.rstrip("/")


def _port(value: object) -> Optional[int]:
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value if 1 <= value <= 65535 else None


def bounded(value: object, low: int, high: int, default: int) -> int:
    """``value`` as a whole number within ``[low, high]``; ``default`` when it
    is not a number at all."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return default
    return max(low, min(high, int(value)))


def parse(block: object) -> VoiceConnectorConfig:
    """The config from the raw block; anything absent or malformed reads as off."""
    if not isinstance(block, dict):
        return VoiceConnectorConfig()
    flags = block.get("vendors")
    flags = flags if isinstance(flags, dict) else {}
    domain_flags = block.get("domains")
    domain_flags = domain_flags if isinstance(domain_flags, dict) else {}
    notify_flags = block.get("notify")
    notify_flags = notify_flags if isinstance(notify_flags, dict) else {}
    return VoiceConnectorConfig(
        enabled=block.get("enabled") is True,
        vendors=frozenset(v for v in VENDORS if flags.get(v) is True),
        port=_port(block.get("port")),
        team_domain=_team_domain(block.get("access_team_domain")),
        audience=str(block.get("access_audience") or "").strip(),
        owner_email=str(block.get("owner_email") or "").strip().lower(),
        reply_timeout_s=bounded(block.get("reply_timeout_s"), REPLY_TIMEOUT_MIN_S,
                                REPLY_TIMEOUT_MAX_S, REPLY_TIMEOUT_DEFAULT_S),
        log_retention_days=bounded(block.get("log_retention_days"), LOG_RETENTION_MIN_DAYS,
                                   LOG_RETENTION_MAX_DAYS, LOG_RETENTION_DEFAULT_DAYS),
        show_steps=block.get("show_steps") is not False,
        domains=frozenset(name for name, on in domain_flags.items()
                          if on is True and isinstance(name, str) and DOMAIN_NAME.match(name)),
        notify=frozenset(k for k in NOTIFY_KINDS if notify_flags.get(k) is True),
    )

"""The ``voice_connector`` block of ``config/webapp_config.json``, read into a
typed, off-by-default config.

Only the literal ``true`` switches anything on: a typo or a string ``"yes"``
leaves the connector, or a vendor, off.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import FrozenSet, List, Optional

#: The vendor paths the connector can serve, ``/<vendor>/mcp`` each.
VENDORS = ("claude", "grok", "chatgpt", "gemini")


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


def parse(block: object) -> VoiceConnectorConfig:
    """The config from the raw block; anything absent or malformed reads as off."""
    if not isinstance(block, dict):
        return VoiceConnectorConfig()
    flags = block.get("vendors")
    flags = flags if isinstance(flags, dict) else {}
    return VoiceConnectorConfig(
        enabled=block.get("enabled") is True,
        vendors=frozenset(v for v in VENDORS if flags.get(v) is True),
        port=_port(block.get("port")),
        team_domain=_team_domain(block.get("access_team_domain")),
        audience=str(block.get("access_audience") or "").strip(),
        owner_email=str(block.get("owner_email") or "").strip().lower(),
    )

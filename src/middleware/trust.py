"""Who is the PC itself, and who is on the tailnet: the auth trust boundary.

Loopback trust skips every other leg (bearer token, Tailscale, passkey), so
this module is the one place that decides it. A request the public edge
forwarded is never the PC, whatever address it arrives from.

Callers that test or patch these names reach them as ``trust.<name>`` so a
patch on this module is seen by every gate.
"""

from __future__ import annotations

import ipaddress
from typing import List, Mapping
from urllib.parse import urlsplit

import psutil

from src.local_caller import is_local_caller

# Tailscale hands every node an address in the CGNAT range. The
# interactive terminal is gated to this range (plus loopback and an
# optional user allowlist) and is refused outright over the public tunnel.
_TAILNET_CGNAT = ipaddress.ip_network("100.64.0.0/10")
# The private ranges a home or office network hands out (RFC 1918 and
# link-local for IPv4, unique-local and link-local for IPv6). The opt-in
# ``terminal_allow_private_lan`` setting trusts them for the terminal routes.
_PRIVATE_LAN = tuple(
    ipaddress.ip_network(n)
    for n in (
        "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "169.254.0.0/16",
        "fc00::/7", "fe80::/10",
    )
)
# Cloudflare's tunnel adds these headers: their presence means the request
# came in over the public edge, never acceptable for a terminal. ``cf-ray`` is
# not in the shared proxy list, so the PC check below refuses it on top: any
# sign of the public edge rules out the PC.
_CLOUDFLARE_HEADERS = ("cf-ray", "cf-connecting-ip")


def via_cloudflare(headers: Mapping[str, str]) -> bool:
    return any(h in headers for h in _CLOUDFLARE_HEADERS)


def is_pc_itself(client_host: str, headers: Mapping[str, str]) -> bool:
    """Is this really the PC talking to itself?

    The loopback bypass exists for the PC's own probes and mirror windows,
    and it skips *everything*: bearer token, Tailscale check, passkey. A
    reverse proxy or tunnel on this host (cloudflared, ``tailscale serve``,
    Funnel) dials the webapp over loopback too, and the client-address
    rewrite in ``app.webapp.serve`` trusts ``127.0.0.1`` only, so the peer
    address alone cannot tell the PC from a forwarded caller.

    The fleet's one rule, :func:`src.local_caller.is_local_caller`, decides:
    a loopback peer with none of the headers a proxy stamps on what it
    forwards. A caller cannot remove them, and the PC's own callers talk to
    the webapp directly and send none. The edge's ``cf-ray`` is refused on
    top (see ``_CLOUDFLARE_HEADERS``).
    """
    return is_local_caller(client_host, headers) and not via_cloudflare(headers)


def from_another_site(headers: Mapping[str, str]) -> bool:
    """Did a browser send this from another site's page?

    The PC's own callers skip every credential, and a browser on the PC will
    send another site's bodyless POST or WebSocket handshake to loopback
    without asking first (WebSockets have no CORS at all). So loopback trust
    holds only for the PC's scripts, which send neither header below, and
    the launcher's own page. A browser names the case two ways:
    ``Sec-Fetch-Site: cross-site``, and an ``Origin`` that is not the host it
    is talking to (``null`` included). A request with no ``Host`` is judged
    by the first alone.
    """
    if headers.get("sec-fetch-site", "") == "cross-site":
        return True
    origin = headers.get("origin", "")
    host = headers.get("host", "")
    if not origin or not host:
        return False
    return urlsplit(origin).netloc.lower() != host.lower()


def is_browser_on_this_pc(client_host: str, headers: Mapping[str, str]) -> bool:
    """Is the caller a browser on this PC, over loopback or its own address?

    A browser on the PC reaches the launcher by its Tailscale name as often
    as by loopback, so the caller's address counts when it is one of this
    host's own. Anything through the public tunnel never is. For what to show
    that browser, never for authorisation: that is :func:`is_pc_itself`.
    """
    if is_pc_itself(client_host, headers):
        return True
    if not client_host or via_cloudflare(headers):
        return False
    try:
        return any(
            addr.address.split("%")[0] == client_host
            for addrs in psutil.net_if_addrs().values()
            for addr in addrs
        )
    except OSError:
        return False


def client_in_tailnet(client_host: str, allowlist: List[str]) -> bool:
    """True when the client IP is loopback, in the tailnet, or allowlisted."""
    try:
        ip = ipaddress.ip_address(client_host)
    except ValueError:
        return False
    if ip.is_loopback or ip in _TAILNET_CGNAT:
        # security-exempt: an address leg, not an admission; every caller tests
        # is_pc_itself first, and a tailnet caller still needs its ticket or
        # bearer and the passkey (terminal_gate.ws_terminal_gate, terminal_http_gate)
        return True
    for entry in allowlist or []:
        try:
            if ip in ipaddress.ip_network(str(entry), strict=False):
                return True
        except ValueError:
            if client_host == str(entry):
                return True
    return False


def client_in_private_lan(client_host: str) -> bool:
    """True when the client IP is in a private (home/office network) range."""
    try:
        ip = ipaddress.ip_address(client_host)
    except ValueError:
        return False
    return any(ip in net for net in _PRIVATE_LAN)

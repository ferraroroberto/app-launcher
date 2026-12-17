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

# Loopback addresses bypass the bearer-token gate so local probes keep
# working without carrying the token. Tunnel traffic arrives with a
# non-loopback client IP and must present the token.
LOOPBACK_HOSTS = frozenset({"127.0.0.1", "::1", "localhost"})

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
# Cloudflare's tunnel adds these headers — their presence means the
# request came in over the public edge, never acceptable for a terminal.
_CLOUDFLARE_HEADERS = ("cf-ray", "cf-connecting-ip")
# What a reverse proxy on this PC (``tailscale serve``, Funnel, nginx, caddy)
# adds when it forwards a request. The proxy dials the webapp over loopback,
# so without this every caller it forwards would look like the PC; and the
# address rewrite in ``app.webapp.serve`` cannot help when the proxy dials
# ``::1`` or sends no ``X-Forwarded-For``.
_PROXY_HEADERS = (
    "x-forwarded-for", "x-forwarded-host", "forwarded", "x-real-ip",
    "tailscale-user-login", "tailscale-funnel-request",
)


def via_cloudflare(headers: Mapping[str, str]) -> bool:
    return any(h in headers for h in _CLOUDFLARE_HEADERS)


def via_proxy(headers: Mapping[str, str]) -> bool:
    """Did a reverse proxy, local or at the edge, forward this request?"""
    return via_cloudflare(headers) or any(h in headers for h in _PROXY_HEADERS)


def is_pc_itself(client_host: str, headers: Mapping[str, str]) -> bool:
    """Is this really the PC talking to itself?

    The loopback bypass exists for the PC's own probes and mirror windows,
    and it skips *everything* — bearer token, Tailscale check, passkey. What
    keeps public-tunnel traffic out of it is that cloudflared runs on this
    host and dials the webapp over loopback, so the request only looks
    non-loopback once the proxy-header middleware ``app.webapp.serve`` wraps
    the app in rewrites the client address from the edge's
    ``X-Forwarded-For``. That rewrite trusts ``127.0.0.1`` only, so it does
    not apply at all when the webapp is bound dual-stack and cloudflared
    resolves ``::1``.

    A proxy stamps its own headers on every request it forwards and a
    caller cannot remove them, so they are the one signal that survives
    however the client address resolves. A request carrying any of them is
    never the PC, whatever it claims to be: the PC's own callers talk to the
    webapp directly and send none.
    """
    return client_host in LOOPBACK_HOSTS and not via_proxy(headers)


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

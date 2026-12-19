"""Whether a request really comes from this machine: one rule for every fleet app.

Apps let this PC skip sign-in: the tray, the restart check and the owner's own
browser need no token. The peer address alone cannot say "this PC", because a
reverse proxy or tunnel on the same machine (Tailscale serve or Funnel, a
Cloudflare tunnel, a local nginx) connects from loopback too, so every caller it
forwards would look local. Those proxies stamp the request with a forwarding
header; a loopback peer with one of :data:`PROXY_HEADERS` is the proxy's hop,
not the caller, and is treated as remote. ::

    from src.local_caller import is_local_caller

    if is_local_caller(request.client.host if request.client else None, request.headers):
        return  # this PC: no sign-in

A caller that does not parse as an address (``None``, Starlette's
``"testclient"``) is not local, so an unknown caller always signs in.

``headers`` is looked up with lower-case names through ``.get``, as
Starlette's, Flask's and aiohttp's case-insensitive header maps answer; pass a
plain ``dict`` with lower-case keys in a test.

Vendor-verbatim (manifest key ``local_caller``): adopters copy this file
byte-identical into their own ``src/``. Stdlib only, Python 3.9.
"""

from __future__ import annotations

import ipaddress
from collections.abc import Mapping

#: Headers a reverse proxy or tunnel sets on what it forwards. Any of them on a
#: loopback request means the peer is the proxy, not the caller; a local client
#: that sets none of them never needs to.
PROXY_HEADERS = (
    "forwarded",
    "x-forwarded-for",
    "x-forwarded-host",
    "x-real-ip",
    "cf-connecting-ip",
    "true-client-ip",
    "tailscale-funnel-request",
    "tailscale-user-login",
)


def is_loopback(host: str | None) -> bool:
    """True for a loopback address (``127.0.0.0/8``, ``::1``, IPv4-mapped loopback) or ``localhost``.

    Says nothing about who sent a request: a URL's host or a bind address, yes;
    a request's peer goes through :func:`is_local_caller`.
    """
    if not host:
        return False
    host = host.strip()
    if host.lower() == "localhost":
        return True
    try:
        address = ipaddress.ip_address(host.split("%", 1)[0])
    except ValueError:
        return False
    mapped = getattr(address, "ipv4_mapped", None)
    return bool(address.is_loopback or (mapped is not None and mapped.is_loopback))


def forwarded_by_proxy(headers: Mapping[str, str]) -> bool:
    """Whether ``headers`` carry any header a reverse proxy or tunnel sets."""
    return any(headers.get(name) is not None for name in PROXY_HEADERS)


def is_local_caller(peer: str | None, headers: Mapping[str, str]) -> bool:
    """Whether a request comes straight from this machine, not through a proxy or tunnel.

    ``peer`` is the socket's remote address (``request.client.host``); a name
    such as ``localhost`` is not a peer address and is refused.
    """
    try:
        ip = ipaddress.ip_address((peer or "").strip().split("%", 1)[0])
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    return ip.is_loopback and not forwarded_by_proxy(headers)

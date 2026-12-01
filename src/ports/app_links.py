"""The address and scheme of every app link the launcher hands out.

Open and Copy URL send a browser to another port on this PC, so the address
has to be one that browser can reach, and the scheme one the app serves.

The address, first one found:

1. The host the browser used to reach the launcher, unless it is loopback or
   the public tunnel (which forwards to the launcher only, never to an app).
2. This PC's private address, the one the PC load sheet shows.
3. ``tailnet_host`` from ``config/config.json``. Last, because a value copied
   from another machine or left stale cannot be told from a right one.

A port bound on loopback only refuses all of those. A browser on this PC gets a
loopback link for it; any other caller gets none, marked "this PC only". Every
socket on the port counts, so a proxy answering for the app on the network
(``tailscale serve``) keeps the link. A bind that could not be read keeps it too.

The scheme of a listener is cached only when a probe got an answer; a probe
that failed or timed out falls back to ``http`` and is tried again.
"""

from __future__ import annotations

import ipaddress
import logging
import socket
import threading
import time
from dataclasses import dataclass
from typing import Collection, Dict, Iterator, Optional, Set, Tuple

from fastapi import Request

from src import system_load
from src.diagnostics import detect_local_scheme, listener_addresses
from src.middleware.trust import is_browser_on_this_pc, via_cloudflare

_log = logging.getLogger(__name__)

# Each host and loopback-only decision is logged once: the running-apps poll asks every few
# seconds. Bounded, because the page host comes from the caller's Host header.
_LOGGED_MAX = 64
_logged: Set[Tuple[str, str]] = set()


def _page_host(request: Request) -> Optional[str]:
    """The host the browser used, when an app on this PC answers there too."""
    if via_cloudflare(request.headers):
        return None
    try:
        host = request.url.hostname or ""
    except ValueError:  # a Host header no URL can be read from
        return None
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        name = host.rstrip(".").lower()
        if name == "localhost" or name.endswith(".localhost"):
            return None
        return host
    if ip.is_loopback or ip.is_unspecified:
        return None
    return f"[{host}]" if ip.version == 6 else host


def _candidates(request: Request, tailnet_host: str) -> Iterator[Tuple[str, Optional[str]]]:
    """Each source with its host, in order; a later one is only read when needed."""
    yield "the page host", _page_host(request)
    yield "the private address", system_load.private_ip()
    yield "tailnet_host", (tailnet_host or "").strip()


def link_host(request: Request, tailnet_host: str) -> Optional[str]:
    """The host to put in an app link for this caller, or ``None`` if none is known."""
    source, host = next(
        (found for found in _candidates(request, tailnet_host) if found[1]),
        ("nothing", None),
    )
    _log_once((source, host or ""), "ℹ️ app links: host %s from %s", host or "unknown", source)
    return host


def _log_once(key: Tuple[str, str], message: str, *args: object) -> None:
    if key not in _logged and len(_logged) < _LOGGED_MAX:
        _logged.add(key)
        _log.info(message, *args)


def _is_loopback(address: str) -> bool:
    """Whether a scanned listen address is loopback; ``*`` (every interface) is not."""
    try:
        ip = ipaddress.ip_address(address.split("%")[0].strip("[]"))
    except ValueError:
        return False
    return (getattr(ip, "ipv4_mapped", None) or ip).is_loopback


def link_host_for_listener(
    request: Request, host: Optional[str], port: int, addresses: Optional[Collection[str]],
) -> Tuple[Optional[str], bool]:
    """The host to link ``port`` at, and whether it has none because it is this PC only.

    ``host`` is :func:`link_host`'s answer, kept unless every one of
    ``addresses`` (what the port is bound on) is loopback.
    """
    if not addresses or not all(_is_loopback(a) for a in addresses):
        return host, False
    client = request.client.host if request.client else ""
    this_pc = is_browser_on_this_pc(client, request.headers)
    reason = "loopback link, the caller is this PC" if this_pc else "no link, this PC only"
    _log_once((f"port {port}", reason), "ℹ️ app links: port %d listens on loopback only: %s", port, reason)
    if not this_pc:
        return None, True
    bare = sorted(a.split("%")[0].strip("[]") for a in addresses)
    if "127.0.0.1" in bare:
        return "127.0.0.1", False
    return ("[::1]" if "::1" in bare else bare[0]), False


def app_url(host: Optional[str], scheme: str, port: int) -> Optional[str]:
    """``<scheme>://<host>:<port>/``, or ``None`` without a host."""
    return f"{scheme}://{host}:{port}/" if host else None


# ------------------------------------------------------------ listener addresses

# The Running card's poll reads each port's bind from here, so it scans the
# socket table this seldom; short enough to follow a proxy switched on or off.
ADDRESS_TTL_SECONDS = 30.0
_addresses: Dict[int, Tuple[Tuple[str, ...], float]] = {}


def port_addresses(port: int, now: Optional[float] = None) -> Optional[Tuple[str, ...]]:
    """What ``port`` is bound on, or ``None`` when that could not be read.

    Blocking (may scan), so call it off the event loop. Only an answer that
    names an address is cached.
    """
    now = time.monotonic() if now is None else now
    known = _addresses.get(port)
    if known is not None and now - known[1] < ADDRESS_TTL_SECONDS:
        return known[0]
    found = listener_addresses(port)
    if found:
        _addresses[port] = (found, now)
    return found


# ------------------------------------------------------------- listener schemes

_PLAIN_REQUEST = b"HEAD / HTTP/1.1\r\nHost: localhost\r\nConnection: close\r\n\r\n"

# An unanswered listener is tried again on each of the next reads (an app still
# starting), then only this often: one that never speaks HTTP costs up to two
# seconds a probe.
QUICK_RETRIES = 3
SLOW_RETRY_SECONDS = 60.0


def _answers_plain_http(port: int, timeout: float = 1.0) -> bool:
    """True when loopback ``port`` replies to a plain request with an HTTP status line."""
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=timeout) as sock:
            sock.settimeout(timeout)
            sock.sendall(_PLAIN_REQUEST)
            reply = b""
            while len(reply) < 5:
                chunk = sock.recv(5 - len(reply))
                if not chunk:
                    break
                reply += chunk
            return reply == b"HTTP/"
    except OSError:
        return False


def probe_scheme(port: int) -> Optional[str]:
    """``"https"`` or ``"http"`` when the listener showed which, else ``None``.

    :func:`detect_local_scheme` says ``http`` for a failed or timed-out probe
    too, so that answer counts only once a plain request gets an HTTP reply.
    """
    if detect_local_scheme(port) == "https":
        return "https"
    return "http" if _answers_plain_http(port) else None


@dataclass
class _Probed:
    scheme: Optional[str]
    tries: int
    at: float


_lock = threading.Lock()
_schemes: Dict[Tuple[int, int], _Probed] = {}


def listener_scheme(pid: int, port: int, now: Optional[float] = None) -> str:
    """The scheme listener ``(pid, port)`` serves; ``http`` while it is unknown.

    Blocking (may probe), so call it off the event loop.
    """
    now = time.monotonic() if now is None else now
    with _lock:
        known = _schemes.get((pid, port))
    if known is not None and (
        known.scheme is not None
        or (known.tries > QUICK_RETRIES and now - known.at < SLOW_RETRY_SECONDS)
    ):
        return known.scheme or "http"
    scheme = probe_scheme(port)
    tries = 1 if known is None else known.tries + 1
    with _lock:
        _schemes[(pid, port)] = _Probed(scheme, tries, now)
    _log.info(
        "ℹ️ app links: port %d (pid %d) scheme probe: %s",
        port, pid, scheme or f"no answer, using http and probing again (try {tries})",
    )
    return scheme or "http"


def forget_gone_listeners(live: Collection[Tuple[int, int]]) -> None:
    """Drop the cached scheme of every ``(pid, port)`` not in ``live``."""
    with _lock:
        for key in [k for k in _schemes if k not in live]:
            del _schemes[key]


def reset() -> None:
    """Forget every cached scheme, address and logged line (tests)."""
    with _lock:
        _schemes.clear()
    _addresses.clear()
    _logged.clear()

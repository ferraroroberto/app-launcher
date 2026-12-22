"""Whether this PC's network works, read without admin rights and without the internet.

Two questions, either of which is enough for ``up``: does the default gateway answer
an ARP request, and does a name resolve. A PC behind a proxy may resolve no outside
name at all, so a failed lookup alone never reads as ``down``. What could not be asked
is ``unknown``. No address, host name or proxy URL is ever returned.
"""

from __future__ import annotations

import ctypes
import logging
import re
import socket
import struct
import sys
import threading
import urllib.request
from typing import Callable, Dict, List, Optional

import psutil

logger = logging.getLogger(__name__)

UP = "up"
DOWN = "down"
ANSWERS = "answers"
NO_ANSWER = "no answer"
NO_ADAPTER = "no adapter"
UNKNOWN = "unknown"

#: An unreachable gateway takes Windows about 3 s to report.
CHECK_TIMEOUT_S = 4.0

# security-exempt: a documentation address that is never contacted; it only asks Windows
# which route leads outside.
# port-host-exempt: an unroutable address used only to look up the default route
_OUTSIDE = "192.0.2.1"
_ROUTE_VIA_GATEWAY = 4
_VPN_NAME = re.compile(
    r"vpn|tailscale|wireguard|zerotier|anyconnect|globalprotect|pangp|zscaler|forti|\b(?:tap|tun|ppp|utun|wg)\d*\b",
    re.IGNORECASE,
)


class _RouteRow(ctypes.Structure):
    """``MIB_IPFORWARDROW``."""

    _fields_ = [(name, ctypes.c_ulong) for name in (
        "dest", "mask", "policy", "next_hop", "if_index", "type", "proto",
        "age", "next_hop_as", "metric1", "metric2", "metric3", "metric4", "metric5")]


def _gateway_windows() -> str:
    helper = ctypes.WinDLL("iphlpapi")
    row = _RouteRow()
    if helper.GetBestRoute(struct.unpack("<L", socket.inet_aton(_OUTSIDE))[0], 0, ctypes.byref(row)):
        return NO_ANSWER  # no route leads outside
    if row.type != _ROUTE_VIA_GATEWAY:
        return UNKNOWN  # a point-to-point link (some VPNs) has no gateway to ask
    mac = (ctypes.c_ubyte * 8)()
    size = ctypes.c_ulong(len(mac))
    failed = helper.SendARP(row.next_hop, 0, mac, ctypes.byref(size))
    return NO_ANSWER if failed else ANSWERS


def _gateway() -> str:
    return _gateway_windows() if sys.platform == "win32" else UNKNOWN


def _dns(name: str) -> str:
    if not name:
        return UNKNOWN
    try:
        socket.getaddrinfo(name, None)
    except OSError:
        return NO_ANSWER
    return ANSWERS


def _bounded(check: Callable[[], str]) -> str:
    """``check``'s answer, ``no answer`` past the time limit, ``unknown`` when it raised."""
    answer: List[str] = []

    def _run() -> None:
        try:
            answer.append(check())
        except Exception as exc:  # noqa: BLE001 -- one unreadable fact must not cost the others
            logger.warning(f"⚠️ network check failed: {type(exc).__name__}")
            answer.append(UNKNOWN)

    worker = threading.Thread(target=_run, name="network-check", daemon=True)
    worker.start()
    worker.join(CHECK_TIMEOUT_S)
    return answer[0] if answer else NO_ANSWER


def _live_adapters() -> Optional[List[str]]:
    """The adapters that are up with an address of their own; ``None`` when unreadable."""
    try:
        stats, addresses = psutil.net_if_stats(), psutil.net_if_addrs()
    except (psutil.Error, OSError):
        return None
    return [
        name for name, entries in addresses.items()
        if name in stats and stats[name].isup and any(
            entry.family in (socket.AF_INET, socket.AF_INET6)
            and not entry.address.lower().startswith(("127.", "169.254.", "::1", "fe80"))
            for entry in entries)
    ]


def verdict(adapters: Optional[int], gateway: str, dns: str) -> str:
    if adapters == 0:
        return DOWN
    if ANSWERS in (gateway, dns):
        return UP
    if gateway == dns == NO_ANSWER:
        return DOWN
    return UNKNOWN


def check(name: str) -> Dict[str, str]:
    """The network now; ``name`` is a host this PC normally resolves (empty: not asked)."""
    adapters = _live_adapters()
    if adapters == []:
        gateway = dns = NO_ADAPTER
    else:
        gateway, dns = _bounded(_gateway), _bounded(lambda: _dns(name))
    if adapters is None:
        vpn = UNKNOWN
    else:
        # A VPN whose adapter has an ordinary name cannot be told apart, so this never says "off".
        vpn = UP if any(_VPN_NAME.search(adapter) for adapter in adapters) else "none seen"
    try:
        proxies = urllib.request.getproxies()
        proxy = "set" if any(proxies.get(kind) for kind in ("http", "https", "all")) else "not set"
    except OSError:
        proxy = UNKNOWN
    return {
        "state": verdict(None if adapters is None else len(adapters), gateway, dns),
        "gateway": gateway, "dns": dns, "vpn": vpn, "proxy": proxy,
    }

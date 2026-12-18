"""Who a usage event came from: you, the chief, a lane, a Job, a test or the
voice connector (src/voice_connector/launcher.py).

The server decides from what it can see about the request, never from a claim
of being the owner: the ``X-Launcher-Origin`` header can only name one of the
other callers, so declaring yourself can lower a request out of the owner's
figures and never raise it into them. A caller that fits no rule is
``unknown``, which no figure counts as the owner's.

Every value here is a closed constant. Nothing read from a request (the
user-agent, the credential, the address) is stored.
"""

from __future__ import annotations

from typing import Dict, Literal, Mapping, Optional, Tuple

from fastapi import Request

from src.auth.api_tokens import constant_time_equals
from src.middleware import trust
from src.middleware.credentials import presented_credential

ORIGINS: Tuple[str, ...] = ("owner", "chief", "lane", "job", "test", "voice", "unknown")
UNKNOWN = "unknown"

#: A scope's name, as the read routes take it.
Scope = Literal["you", "lanes", "scripted", "unknown"]

#: The groups figures are counted in, and the origins each holds. The three the
#: Usage sheet shows as tabs, plus the rows nobody can be named for.
SCOPES: Dict[str, Tuple[str, ...]] = {
    "you": ("owner",),
    "lanes": ("chief", "lane"),
    "scripted": ("job", "test", "voice"),
    "unknown": (UNKNOWN,),
}

#: The header a scripted caller or a test harness sends; static/api.js adds it
#: for an automated browser.
ORIGIN_HEADER = "x-launcher-origin"
#: What that header may name. ``owner`` is absent on purpose.
DECLARABLE = frozenset({"chief", "lane", "job", "test", "voice"})


def _from_a_page(headers: Mapping[str, str]) -> bool:
    """A browser page sent this: a browser user-agent plus the same-origin
    marks a script does not send unless it forges them. ``Sec-Fetch-Site`` is
    absent over plain HTTP off the PC, where a POST still carries ``Origin``."""
    if not headers.get("user-agent", "").startswith("Mozilla/"):
        return False
    site = headers.get("sec-fetch-site")
    if site:
        return site == "same-origin"
    return bool(headers.get("origin"))


def classify(
    client_host: str, headers: Mapping[str, str], presented: str, auth_token: str
) -> str:
    """The origin of one request.

    In order: what the caller declares about itself (never ``owner``); a
    headless browser is a ``test``; anything that is not a page is
    ``unknown``; a page on the PC itself is the owner's, and a page anywhere
    else is the owner's only with the owner's own login. A minted API token or
    the delegate token is a script's credential, not a login.
    """
    declared = headers.get(ORIGIN_HEADER)
    if declared is not None:
        value = declared.strip().lower()
        return value if value in DECLARABLE else UNKNOWN
    if "headless" in headers.get("user-agent", "").lower():
        return "test"
    if not _from_a_page(headers):
        return UNKNOWN
    if trust.is_pc_itself(client_host, headers):
        return "owner"
    token = (auth_token or "").strip()
    if presented and token and constant_time_equals(presented, token):
        return "owner"
    return UNKNOWN


def declared(headers: Mapping[str, str]) -> Optional[str]:
    """The caller a request declares itself to be, when it names one; never
    ``owner``. A route uses it to tell a scripted caller's write from a tap."""
    value = headers.get(ORIGIN_HEADER, "").strip().lower()
    return value if value in DECLARABLE else None


def request_origin(request: Request, auth_token: str) -> str:
    """:func:`classify` for a live request."""
    client_host = request.client.host if request.client else ""
    return classify(client_host, request.headers, presented_credential(request), auth_token)


def launch_origin(
    request: Optional[Request], auth_token: str, *, chief_dispatch: bool = False
) -> str:
    """Who opened a session.

    No request means the app opened it itself (an autostart or a heal), which
    counts as a ``job``. A launch the chief dispatched (loopback, a chief
    alive, no page behind it) is a ``lane``; a page's own tap stays the
    owner's even while a chief runs.
    """
    if request is None:
        return "job"
    origin = request_origin(request, auth_token)
    if origin == UNKNOWN and chief_dispatch:
        return "lane"
    return origin


def request_device_class(request: Optional[Request]) -> str:
    """``phone``, ``tablet`` or ``desktop``, the usage log's own classes. An
    iPad that asks for the desktop site reads as ``desktop``."""
    agent = request.headers.get("user-agent", "") if request is not None else ""
    if "iPad" in agent or ("Android" in agent and "Mobi" not in agent):
        return "tablet"
    if "Mobi" in agent or "iPhone" in agent:
        return "phone"
    return "desktop"

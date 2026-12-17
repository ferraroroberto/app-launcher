"""Whether folder-explorer can answer for the Chief's email, read live.

folder-explorer owns every email and Outlook read on this PC; the launcher only
asks its search status, so with folder-explorer absent everything here still
works and email is simply off. Nothing here reads, keeps or logs a mail: the
answer's own ``reason`` text is the only free text passed on, and it is
folder-explorer's account of its index, never message content.

:func:`status` is what ``GET /api/email/status`` serves. Its ``state`` is one of
``off`` (the switch, never probed), ``available``, ``unreachable`` (nothing
answered, or what answered was not folder-explorer) and ``not-set-up``
(folder-explorer answered and its email part cannot search yet).
A probe that cannot establish a fact is ``unreachable``, never ``available``.
"""

from __future__ import annotations

import logging
from typing import Any, Dict

from src import hub_endpoint
from src.clients import _loopback_http

logger = logging.getLogger(__name__)

SERVICE = "folder-explorer"
ENDPOINT_NAME = "folder_explorer"
# folder-explorer serves its service API over https only (a plain-http request gets no answer).
# port-host-exempt: the documented default of folder-explorer's service API, a service this repo does not own
DEFAULT_URL = "https://127.0.0.1:8453"
STATUS_PATH = "/api/v1/search/status"
# folder-explorer answers its status from a local index in milliseconds.
_TIMEOUT = 3.0

OFF = "off"
AVAILABLE = "available"
UNREACHABLE = "unreachable"
NOT_SET_UP = "not-set-up"


class FolderExplorerError(_loopback_http.LoopbackError):
    """folder-explorer did not answer its status as folder-explorer does."""


def base_url() -> str:
    """The address asked: the environment variable or ``~/.fleet/endpoints.toml``
    when one is set (``folder_explorer``), else folder-explorer's default.
    A value that cannot be used is not replaced by the default: the caller
    reports it instead of reaching some other service."""
    found = hub_endpoint.configured(ENDPOINT_NAME)
    return found.url if found is not None else DEFAULT_URL


def _payload(state: str, reason: str, url: str, *, enabled: bool = True) -> Dict[str, Any]:
    return {"enabled": enabled, "state": state, "reason": reason, "base_url": url}


def _email_part(body: Any) -> Any:
    return body.get("emails") if isinstance(body, dict) else None


def status(enabled: bool) -> Dict[str, Any]:
    """``{enabled, state, reason, base_url}``; blocking, one short GET when ``enabled``."""
    found = hub_endpoint.configured(ENDPOINT_NAME)
    if not enabled:
        return _payload(OFF, "", found.url if found is not None else DEFAULT_URL, enabled=False)
    if found is not None and not found.url:
        # Set but unusable: its own reason, and nothing is probed at some other address.
        return _payload(UNREACHABLE, found.reason, "")
    url = found.url if found is not None else DEFAULT_URL
    try:
        body = _loopback_http.request(
            "GET", f"{url.rstrip('/')}{STATUS_PATH}", error=FolderExplorerError, service=SERVICE,
            timeout=_TIMEOUT, allow_empty=False, verify=False,
        )
    except FolderExplorerError as exc:
        # The transport's own text is too long for a phone and may carry the URL's detail.
        logger.info("ℹ️ folder-explorer status not answered at %s (HTTP %s)", url, exc.status)
        return _payload(UNREACHABLE, f"Nothing answered at {url}. Is folder-explorer running?", url)
    part = _email_part(body)
    if not isinstance(part, dict) or not isinstance(part.get("state"), str):
        logger.info("⚠️ %s answered a status this launcher cannot read", url)
        return _payload(UNREACHABLE, f"{url} answered, but not as {SERVICE} does.", url)
    if part["state"] == "ok":
        return _payload(AVAILABLE, "", url)
    reason = part.get("reason")
    return _payload(NOT_SET_UP, reason if isinstance(reason, str) and reason else "Email is not set up in folder-explorer.", url)

"""The voice connector's only way into the launcher: GET requests to the
webapp on this PC's loopback, over the shared keep-alive pool.

A caller on loopback that sends no proxy header is "this PC" to the webapp
and skips its sign-in (``src/middleware/bearer.py``, ``src/middleware/trust.py``),
so this client sends exactly two headers of its own: ``X-Launcher-Origin``,
so audit and usage lines tell voice from taps, and ``Accept``. It never
forwards anything from the vendor's request.

Only reads: :data:`READ_ROUTES` is the whole list of paths it may ask for,
and anything else is refused before a request is made.
"""

from __future__ import annotations

import logging
import re
import threading
from pathlib import Path
from typing import Any, Callable, Dict, Mapping, Optional

import requests

from src.clients._loopback_http import pooled_request

logger = logging.getLogger(__name__)

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
_CERT_DIR = PROJECT_ROOT / "webapp" / "certificates"

#: The origin the webapp records for the connector's calls (src/usage/origin.py).
ORIGIN = "voice"

#: A read is quick or it is a sign the webapp is wedged; the voice model is
#: waiting on the answer, so a slow route fails rather than hangs.
TIMEOUT_S = 10.0

#: Every route this client may call, all GET. A path outside these is a bug in
#: the caller, refused here so no tool can reach a route that changes a session.
READ_ROUTES = (
    re.compile(r"^/api/claude-code/sessions$"),
    re.compile(r"^/api/board$"),
    re.compile(r"^/api/board/chief-plan$"),
    re.compile(r"^/api/claude-code/sessions/[A-Za-z0-9_-]+/transcript$"),
    re.compile(r"^/api/board/sessions/[A-Za-z0-9_-]+/exchange$"),
    re.compile(r"^/api/claude-code/sessions/[A-Za-z0-9_-]+/plan-picker$"),
    re.compile(r"^/api/claude-code/sessions/[A-Za-z0-9_-]+/permission-prompt$"),
    re.compile(r"^/api/life-os/skills$"),  # term-app-exempt: the Life OS API path
    re.compile(r"^/api/life-os/skills/[A-Za-z0-9_.-]+/conversations$"),  # term-app-exempt: the Life OS API path
    re.compile(r"^/api/life-os/conversations/search$"),  # term-app-exempt: the Life OS API path
)


class LauncherUnreachable(Exception):
    """Nothing answered on the webapp's port: the launcher is down or restarting."""


class LauncherError(Exception):
    """The webapp answered with an error status."""

    def __init__(self, status: int, detail: str) -> None:
        super().__init__(f"launcher answered {status}: {detail}")
        self.status = status
        self.detail = detail


#: ``fetch(path, params) -> body``: what the tools call. The real one is
#: :meth:`LauncherClient.get`; tests pass a fake launcher's.
Fetch = Callable[[str, Optional[Mapping[str, Any]]], Dict[str, Any]]


def is_read_route(path: str) -> bool:
    return any(pattern.match(path) for pattern in READ_ROUTES)


class LauncherClient:
    """GETs against the webapp on ``127.0.0.1:<port>``."""

    def __init__(self, port: int, *, base_url: Optional[str] = None) -> None:
        self._port = port
        # The webapp serves HTTPS when its certificate is provisioned, plain
        # HTTP otherwise; a fixed base (tests) skips the choice.
        self._base = base_url
        self._lock = threading.Lock()

    def _base_url(self) -> str:
        with self._lock:
            if self._base is None:
                tls = (_CERT_DIR / "cert.pem").exists() and (_CERT_DIR / "key.pem").exists()
                self._base = f"{'https' if tls else 'http'}://127.0.0.1:{self._port}"
            return self._base

    def get(self, path: str, params: Optional[Mapping[str, Any]] = None) -> Dict[str, Any]:
        if not is_read_route(path):
            raise ValueError(f"the voice connector may not call {path}")
        url = self._base_url() + path
        try:
            # security-exempt: loopback to this PC's own webapp, whose certificate names the tailnet host
            resp = pooled_request(
                "GET", url, timeout=TIMEOUT_S, verify=False,
                params=dict(params or {}),
                headers={"X-Launcher-Origin": ORIGIN, "Accept": "application/json"},
            )
        except requests.RequestException as exc:
            logger.info(f"ℹ️ voice connector: launcher not reachable for {path}: {exc.__class__.__name__}")
            raise LauncherUnreachable(str(exc)) from exc
        if resp.status_code >= 400:
            try:
                body = resp.json()
                detail = str(body.get("detail") or "") if isinstance(body, dict) else ""
            except ValueError:
                detail = ""
            logger.info(f"ℹ️ voice connector: launcher answered {resp.status_code} for {path}")
            raise LauncherError(resp.status_code, detail or f"HTTP {resp.status_code}")
        try:
            body = resp.json()
        except ValueError as exc:
            raise LauncherError(resp.status_code, "the answer was not JSON") from exc
        return body if isinstance(body, dict) else {}

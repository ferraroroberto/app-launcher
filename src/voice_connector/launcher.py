"""The voice connector's only way into the launcher: requests to the webapp
on this PC's loopback, over the shared keep-alive pool.

A caller on loopback that sends no proxy header is "this PC" to the webapp
and skips its sign-in (``src/middleware/bearer.py``, ``src/middleware/trust.py``),
so this client sends exactly two headers of its own: ``X-Launcher-Origin``,
so audit and usage lines tell voice from taps, and ``Accept``. It never
forwards anything from the vendor's request.

:data:`READ_ROUTES` is the whole list of paths it may GET and
:data:`WRITE_ROUTES` the whole list it may POST to; anything else is refused
before a request is made. No write route arms the connector or moves its
switches: those routes are absent on purpose, so no tool can reach them.
"""

from __future__ import annotations

import logging
import re
import threading
from pathlib import Path
from typing import Any, Callable, Dict, Mapping, Optional, Tuple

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
    re.compile(r"^/api/voice-connector/telegram/chats$"),
    re.compile(r"^/api/claude-code/sessions$"),
    re.compile(r"^/api/board$"),
    re.compile(r"^/api/board/chief-plan$"),
    re.compile(r"^/api/board/issues/[A-Za-z0-9_.-]+/\d+$"),
    re.compile(r"^/api/board/proof/[A-Za-z0-9_.-]+/\d+/detail$"),
    re.compile(r"^/api/board/design-review$"),
    re.compile(r"^/api/claude-code/sessions/[A-Za-z0-9_-]+/transcript$"),
    re.compile(r"^/api/board/sessions/[A-Za-z0-9_-]+/exchange$"),
    re.compile(r"^/api/claude-code/sessions/[A-Za-z0-9_-]+/plan-picker$"),
    re.compile(r"^/api/claude-code/sessions/[A-Za-z0-9_-]+/permission-prompt$"),
    re.compile(r"^/api/life-os/skills$"),  # term-app-exempt: the Life OS API path
    re.compile(r"^/api/life-os/skills/[A-Za-z0-9_.-]+/conversations$"),  # term-app-exempt: the Life OS API path
    re.compile(r"^/api/life-os/conversations/search$"),  # term-app-exempt: the Life OS API path
    re.compile(r"^/api/apps$"),
    re.compile(r"^/api/claude-code/projects/[A-Za-z0-9_.-]+/resume-sessions$"),
)

#: Every route the write tools may POST to: send, start, resume, stop,
#: rename, switch model, the chief, Life OS, the Board's issue routes, and
#: the answers to a question, a plan, a permission prompt and the Board's sheet,
#: the quick off for batch confirm, and a message to a switched-on Telegram chat.
WRITE_ROUTES = (
    re.compile(r"^/api/claude-code/sessions/[A-Za-z0-9_-]+/input$"),
    re.compile(r"^/api/claude-code/sessions/[A-Za-z0-9_-]+/stop$"),
    re.compile(r"^/api/claude-code/sessions/[A-Za-z0-9_-]+/rename$"),
    re.compile(r"^/api/claude-code/sessions/[A-Za-z0-9_-]+/model$"),
    re.compile(r"^/api/apps/[A-Za-z0-9_.-]+/launch$"),
    re.compile(r"^/api/board/chief/ensure$"),
    re.compile(r"^/api/life-os/skills/[A-Za-z0-9_.-]+/launch$"),  # term-app-exempt: the Life OS API path
    re.compile(r"^/api/life-os/skills/[A-Za-z0-9_.-]+/conversations/launch$"),  # term-app-exempt: the Life OS API path
    re.compile(r"^/api/life-os/skills/[A-Za-z0-9_.-]+/conversations/resume-latest$"),  # term-app-exempt: the Life OS API path
    re.compile(r"^/api/board/issues/start$"),
    re.compile(r"^/api/board/issues/file$"),
    re.compile(r"^/api/claude-code/sessions/[A-Za-z0-9_-]+/answer$"),
    re.compile(r"^/api/claude-code/sessions/[A-Za-z0-9_-]+/plan-answer$"),
    re.compile(r"^/api/claude-code/sessions/[A-Za-z0-9_-]+/permission-answer$"),
    re.compile(r"^/api/board/answers$"),
    # Turns batch confirm off only; nothing here can turn it on.
    re.compile(r"^/api/voice-connector/batching-off$"),
    # The launcher checks the owner's switches itself; nothing here can move one.
    re.compile(r"^/api/voice-connector/telegram/send$"),
)

#: A send or a start can wait on the session-host's own settle-and-verify
#: (the input route's ingest check, a spawn) and, for a send to a session still
#: booting, on its readiness and the turn's start (app/webapp/session_delivery.py):
#: longer than a read, still bounded.
WRITE_TIMEOUT_S = 90.0


class LauncherUnreachable(Exception):
    """Nothing answered on the webapp's port: the launcher is down or restarting."""


class LauncherError(Exception):
    """The webapp answered with an error status."""

    def __init__(self, status: int, detail: str) -> None:
        super().__init__(f"launcher answered {status}: {detail}")
        self.status = status
        self.detail = detail


class WriteOutcomeUnknown(Exception):
    """A write went out but no answer came back: it may or may not have
    happened, so it is reported as unconfirmed and never resent."""


#: ``fetch(path, params) -> body``: what the tools call. The real one is
#: :meth:`LauncherClient.get`; tests pass a fake launcher's.
Fetch = Callable[[str, Optional[Mapping[str, Any]]], Dict[str, Any]]

#: ``post(path, body) -> (status, body)``: what the write tools call. The real
#: one is :meth:`LauncherClient.post`; tests pass a fake launcher's.
Post = Callable[[str, Mapping[str, Any]], Tuple[int, Dict[str, Any]]]


def is_read_route(path: str) -> bool:
    return any(pattern.match(path) for pattern in READ_ROUTES)


def is_write_route(path: str) -> bool:
    return any(pattern.match(path) for pattern in WRITE_ROUTES)


def error_detail(resp: requests.Response) -> str:
    """An error answer's ``detail``, or ``""`` when the body carries none."""
    try:
        body = resp.json()
        return str(body.get("detail") or "") if isinstance(body, dict) else ""
    except ValueError:
        return ""


def _never_connected(exc: requests.RequestException) -> bool:
    """Whether a failed write provably never reached the webapp: a refused
    or timed-out connection. Anything else may have been received."""
    if isinstance(exc, requests.ConnectTimeout):
        return True
    return isinstance(exc, requests.ConnectionError) and (
        "NewConnectionError" in str(exc) or "refused" in str(exc).lower()
    )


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
            logger.info(f"ℹ️ voice connector: launcher answered {resp.status_code} for {path}")
            raise LauncherError(resp.status_code, error_detail(resp) or f"HTTP {resp.status_code}")
        try:
            body = resp.json()
        except ValueError as exc:
            raise LauncherError(resp.status_code, "the answer was not JSON") from exc
        return body if isinstance(body, dict) else {}

    def post(self, path: str, body: Mapping[str, Any]) -> Tuple[int, Dict[str, Any]]:
        """One write: ``(status, body)`` for a 2xx answer (the input route's
        202 means queued, so the status is kept). An error status raises
        :class:`LauncherError`; a connection that never opened raises
        :class:`LauncherUnreachable`, and any other missing answer
        :class:`WriteOutcomeUnknown`."""
        if not is_write_route(path):
            raise ValueError(f"the voice connector may not write to {path}")
        url = self._base_url() + path
        try:
            # security-exempt: loopback to this PC's own webapp, whose certificate names the tailnet host
            resp = pooled_request(
                "POST", url, timeout=WRITE_TIMEOUT_S, verify=False, json=dict(body),
                headers={"X-Launcher-Origin": ORIGIN, "Accept": "application/json"},
            )
        except requests.RequestException as exc:
            if _never_connected(exc):
                logger.info(f"ℹ️ voice connector: launcher not reachable for {path}: {exc.__class__.__name__}")
                raise LauncherUnreachable(str(exc)) from exc
            logger.warning(f"⚠️ voice connector: write to {path} went out, no answer: {exc.__class__.__name__}")
            raise WriteOutcomeUnknown(str(exc)) from exc
        if resp.status_code >= 400:
            logger.info(f"ℹ️ voice connector: launcher answered {resp.status_code} for {path}")
            raise LauncherError(resp.status_code, error_detail(resp) or f"HTTP {resp.status_code}")
        try:
            answer = resp.json()
        except ValueError:
            answer = {}
        return resp.status_code, answer if isinstance(answer, dict) else {}

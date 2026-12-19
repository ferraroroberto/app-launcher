"""Password login → bearer token swap, and the single-use URL tickets that
stand in for that token where a header cannot ride.

The bearer token in `webapp_config.json` is never sent to the client until
a correct password is presented. Failed attempts and successful logins
both land in `webapp/auth.log` (separate from the main launcher log so a
phone-side review is easy).
"""

from __future__ import annotations

import logging
import time
from typing import Any, Callable, Dict, Optional

from fastapi import APIRouter, FastAPI, HTTPException, Request

from app.webapp.bind import state_from_env
from app.webapp.observability import ensure_file_log_handler
from app.webapp.routers._helpers import PROJECT_ROOT, maybe_json
from src import password
from src.auth.url_tickets import TICKET_TTL_SECONDS, TicketStore, normalize_path
from src.auth.webauthn_gate import WebAuthnGate
from src.local_caller import is_loopback
from src.login_alert import build_login_alert
from src.login_lockout import LoginLockout, retry_after_header
from src.middleware import trust
from src.middleware.credentials import credential_accepted, presented_credential
from src.notify import Notifier, TelegramConfig, build_notifier
from src.remote_bind import STATE_NO_PASSWORD
from src.security_routes import security_router
from src.webapp_config import WebappConfig, load_webapp_config, save_webapp_config

logger = logging.getLogger(__name__)
auth_logger = logging.getLogger("launcher.auth")
_AUTH_LOG_PATH = PROJECT_ROOT / "webapp" / "auth.log"


def ensure_log_handler() -> None:
    """Attach the auth.log file handler exactly once. Idempotent — safe to
    call from `create_app()` on every boot."""
    ensure_file_log_handler(_AUTH_LOG_PATH, auth_logger)


router = APIRouter()

APP_NAME = "app-launcher"


def _telegram_notifier(cfg: WebappConfig) -> Optional[Notifier]:
    """The alerts-chat notifier, or None when token or chat id is unset."""
    token = cfg.telegram_bot_token
    chat_id = cfg.telegram_chat_id
    if not (token and chat_id):
        return None
    return build_notifier("telegram", TelegramConfig(token, chat_id))


def build_login_lockout(
    get_config: Callable[[], WebappConfig],
    *,
    make_notifier: Callable[[WebappConfig], Optional[Notifier]] = _telegram_notifier,
    spawn: Optional[Callable[[Callable[[], None]], None]] = None,
    clock: Callable[[], float] = time.monotonic,
) -> LoginLockout:
    """The app's one lock-out, alerting through the vendored login alert.

    The notifier is built per alert from the live config, so a token or chat
    change in Settings applies without a restart. ``spawn`` replaces the
    alert's send thread in tests.
    """
    def notifier_source() -> Optional[Notifier]:
        return make_notifier(get_config())
    on_alert = (
        build_login_alert(APP_NAME, notifier_source)
        if spawn is None
        else build_login_alert(APP_NAME, notifier_source, run=spawn)
    )
    return LoginLockout(on_alert=on_alert, clock=clock)


def password_change_guard(request: Request) -> None:
    """Who may read or set the sign-in password, on top of the auth middleware.

    A minted API token is for automation: one that set the password could sign
    in with it and keep the permanent token after being revoked. A write must
    be declared JSON, which a page on another origin cannot send to the PC's
    unauthenticated loopback without a preflight.
    """
    if getattr(request.state, "token_id", None):
        raise HTTPException(status_code=403, detail="an API token cannot manage the password")
    content_type = request.headers.get("content-type", "")
    if request.method == "POST" and not content_type.startswith("application/json"):
        raise HTTPException(status_code=415, detail="send application/json")


def build_security_router(app: FastAPI) -> APIRouter:
    """``GET``/``POST /api/security/password`` for the Settings Security group.

    Every sign-in reads the stored hash, so a new password applies at once;
    what a restart changes is the bind. A server started with no password
    listens on this PC only, and the first password opens it to the phone on
    the next start. ``legacy`` follows a config reload. Sign-in from another
    device also needs the access token, so the first password save creates it.
    """
    return security_router(
        guard=password_change_guard,
        restart_needed=lambda: state_from_env() == STATE_NO_PASSWORD,
        legacy=lambda: app.state.webapp_config.auth_password,
        read_access_token=lambda: app.state.webapp_config.auth_token,
        store_access_token=lambda token: store_access_token(app, token),
    )


def store_access_token(app: FastAPI, token: str) -> None:
    """Persist a new access token and hand it to the running app, so sign-in works without a restart."""
    # Re-read the file so every other setting stays as it is on disk.
    cfg = load_webapp_config()
    cfg.auth_token = token
    save_webapp_config(cfg)
    app.state.webapp_config.auth_token = token


def _client_key(client_host: str, headers: Any) -> str:
    """The address the lock-out counts a caller under.

    A loopback socket carrying the tunnel's headers is a public request that
    reached us over loopback, so every such caller would share one counter
    and one stranger could lock out the owner; the edge's client header names
    the real caller. A non-loopback socket never gets to say who it is.
    """
    if is_loopback(client_host) and trust.via_cloudflare(headers):
        return (headers.get("cf-connecting-ip") or "").strip() or client_host
    return client_host


@router.post("/api/login")
async def login(request: Request) -> Dict[str, Any]:
    cfg: WebappConfig = request.app.state.webapp_config
    client_host = request.client.host if request.client else "?"
    lockout: LoginLockout = request.app.state.login_lockout
    exempt = trust.is_pc_itself(client_host, request.headers)
    key = _client_key(client_host, request.headers)
    wait = 0.0 if exempt else lockout.retry_after(key)
    if wait > 0:
        auth_logger.warning(f"🔒 Login refused for {client_host}: locked out")
        raise HTTPException(
            status_code=429,
            detail="too many attempts",
            headers=retry_after_header(wait),
        )
    if not password.is_configured(legacy=cfg.auth_password):
        auth_logger.info(
            f"⚠️  Login attempt from {client_host} but no password configured"
        )
        raise HTTPException(
            status_code=503, detail="password auth not configured"
        )
    if not cfg.auth_token:
        auth_logger.info(
            f"⚠️  Login attempt from {client_host} but no auth_token configured"
        )
        raise HTTPException(
            status_code=503, detail="bearer token not configured"
        )
    body = await maybe_json(request)
    presented = str(body.get("password") or "")
    if not password.check_password(presented, legacy=cfg.auth_password):
        auth_logger.warning(
            f"🚨 Failed password attempt from {client_host} "
            f"(presented: {len(presented)} chars)"
        )
        if not exempt:
            lockout.record_failure(key)
        raise HTTPException(status_code=401, detail="bad password")
    lockout.reset(key)
    auth_logger.info(f"🔓 Password login from {client_host}")
    return {"token": cfg.auth_token}


@router.post("/api/auth/ticket")
async def mint_url_ticket(request: Request) -> Dict[str, Any]:
    """A single-use ticket for one URL that cannot carry the bearer header.

    The middleware has already authenticated this request by its header. The
    caller's credential is re-checked against the path the ticket opens, so a
    narrowed token cannot mint its way past its scope, and the passkey token
    in ``X-Terminal-Token`` is recorded so the ticket can stand in for it.
    """
    body = await maybe_json(request)
    path = normalize_path(str(body.get("path") or ""))
    if not path.startswith("/api/"):
        raise HTTPException(status_code=400, detail="path must be an /api/ path")
    cfg: WebappConfig = request.app.state.webapp_config
    client_host = request.client.host if request.client else ""
    if not trust.is_pc_itself(client_host, request.headers) and not credential_accepted(
        cfg, presented_credential(request), "GET", path,
    ):
        raise HTTPException(status_code=403, detail="this token may not open that path")
    gate: WebAuthnGate = request.app.state.webauthn_gate
    passkey_ok = gate.valid_terminal_token(request.headers.get("x-terminal-token", ""))
    store: TicketStore = request.app.state.url_tickets
    return {
        "ticket": store.mint(path, passkey_ok=passkey_ok),
        "expires_in": TICKET_TTL_SECONDS,
    }

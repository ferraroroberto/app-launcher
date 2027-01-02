"""``GET``/``POST /api/security/password``: set the app password from Settings.

The server half of ``app/webapp/static/_vendored/access/security-settings/``. The
Settings "Password" row reads whether a password is stored, and its sheet posts
a new one here instead of the owner running ``python -m src.password set`` in a
terminal. The script stays: it is the fallback when the page cannot be reached.

    from src import password, remote_bind
    from src.security_routes import security_router

    bind = remote_bind.resolve_bind(...)      # the decision the app started with
    app.include_router(security_router(
        guard=require_auth,   # the dependency the app's other write routes use
        restart_needed=lambda: bind.state == remote_bind.STATE_NO_PASSWORD,
        legacy=lambda: cfg.auth_password,     # omit when the app has no old plaintext value
        # Only for an app whose sign-in also needs an access token:
        read_access_token=lambda: cfg.auth_token,
        store_access_token=save_token,        # persists it and updates the live config
    ))

**One store.** The route writes through :func:`src.password.set_password`, so
the hash lands in the same file and format the script writes, and each path
accepts what the other set.

**Auth belongs to the app.** ``guard`` is required: whoever can call the app's
other write routes (a signed-in caller, or this PC) can set the password.

**Restart is the app's answer.** Every login reads the stored hash, so a new
password is used at once. What a restart changes is state the app fixed when
it started, chiefly the bind: with no password ``remote_bind`` keeps the app
on loopback, and only a restart opens it to the phone. ``restart_needed`` is
read after each save and returned as ``{"restart_needed": bool}``; the sheet
words its result from it and offers the app's own restart.

**A password brings its access token.** An app whose sign-in from another
device also needs an access token passes ``read_access_token`` and
``store_access_token``. When a save finds no token, the route makes one the
way the token scripts do (``secrets.token_urlsafe(32)``) and hands it to
``store_access_token``, which must persist it and update what the running app
reads, so sign-in works without a restart. An existing token is never
replaced. The reply says only ``{"access_token_created": bool}``; the value is
never returned or logged.

**A write must be declared JSON.** A ``POST`` whose ``Content-Type`` is not
``application/json`` is refused with 415 before its body is read, so the route
accepts only what the sheet sends, whatever ``guard`` lets through.

**A new password has at least** ``password.MIN_LENGTH`` **characters.** The
floor is :mod:`src.password`'s, the one the script refuses by; the login check
has none, so a shorter password already stored keeps working until it is changed.

**The password is never logged or echoed.** A refusal names the problem, never
the value; ``src/password.py`` logs only that a hash was stored.

Vendor-verbatim: adopters copy this file byte-identical into their own ``src/``
beside ``src/password.py`` (manifest key ``security_routes``, which requires
``password`` and ``safe_body``). FastAPI is imported only inside :func:`security_router`.
"""

# No ``from __future__ import annotations``: FastAPI reads the handler's
# annotations at runtime, and ``Request`` is imported inside the factory.
# Python 3.9 stays supported: ``Optional[X]`` not ``X | None``.
import logging
import secrets
import threading
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any, Optional

from src import password
from src.safe_files.safe_body import limited_json

if TYPE_CHECKING:
    from fastapi import APIRouter

PATH = "/api/security/password"
# Long enough for any passphrase; the cap keeps a request from buying a long hash.
MAX_LENGTH = 1024
# Room for that password with every character escaped in JSON.
MAX_BODY_BYTES = 16_384
JSON_MEDIA_TYPE = "application/json"
# 32 random bytes, URL-safe: the size every fleet token script generates.
TOKEN_BYTES = 32

logger = logging.getLogger(__name__)


def is_json_request(content_type: Optional[str]) -> bool:
    """Whether a ``Content-Type`` header names exactly ``application/json`` (parameters allowed)."""
    return (content_type or "").split(";", 1)[0].strip().lower() == JSON_MEDIA_TYPE


def validation_error(body: Any) -> Optional[str]:
    """Why ``body`` is not a usable ``{"password": ...}``; None when it is."""
    if not isinstance(body, dict) or not isinstance(body.get("password"), str):
        return "send a JSON object with a password string"
    if len(body["password"]) < password.MIN_LENGTH:
        return password.TOO_SHORT
    if len(body["password"]) > MAX_LENGTH:
        return f"the password must be at most {MAX_LENGTH} characters"
    return None


def security_router(
    *,
    guard: Callable[..., Any],
    restart_needed: Callable[[], bool],
    legacy: Callable[[], str] = lambda: "",
    read_access_token: Optional[Callable[[], str]] = None,
    store_access_token: Optional[Callable[[str], None]] = None,
    path: Optional[Path] = None,
) -> "APIRouter":
    """``GET``/``POST /api/security/password`` behind ``guard``; see the module docstring.

    ``read_access_token`` and ``store_access_token`` come together or not at
    all. ``path`` is the hash file, for a test; the app leaves it out, so
    ``APP_PASSWORD_FILE`` or ``config/app_password.json`` applies as for its login.
    """
    from fastapi import APIRouter, Depends, HTTPException, Request, Response
    from starlette.concurrency import run_in_threadpool

    if (read_access_token is None) != (store_access_token is None):
        raise ValueError("pass read_access_token and store_access_token together")
    # Two saves at once must not both find no token and each store a different one.
    token_lock = threading.Lock()

    def save(new_password: str) -> bool:
        """Store the password, then the access token if the app has none; whether one was made."""
        password.set_password(new_password, path)
        if read_access_token is None or store_access_token is None:
            return False
        with token_lock:
            if read_access_token():
                return False
            store_access_token(secrets.token_urlsafe(TOKEN_BYTES))
        logger.info("✅ Created the access token with the new password")
        return True

    router = APIRouter(dependencies=[Depends(guard)])

    @router.get(PATH)
    def password_status(response: Response) -> dict[str, bool]:
        response.headers["Cache-Control"] = "no-store"
        return {"configured": password.is_configured(legacy=legacy(), path=path)}

    @router.post(PATH)
    async def set_app_password(request: Request, response: Response) -> dict[str, bool]:
        if not is_json_request(request.headers.get("content-type")):
            raise HTTPException(status_code=415, detail=f"send {JSON_MEDIA_TYPE}")
        try:
            body = await limited_json(request, MAX_BODY_BYTES)
        except ValueError:
            body = None
        problem = validation_error(body)
        if problem:
            raise HTTPException(status_code=422, detail=problem)
        # The hash takes a few tenths of a second by design, so it runs off the event loop.
        created = await run_in_threadpool(save, body["password"])
        response.headers["Cache-Control"] = "no-store"
        return {"restart_needed": bool(restart_needed()), "access_token_created": created}

    return router

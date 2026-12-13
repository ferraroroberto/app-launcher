"""``GET``/``POST /api/security/password``: set the app password from Settings.

The server half of ``app/webapp/static/_vendored/security-settings/``. The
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

**The password is never logged or echoed.** A refusal names the problem, never
the value; ``src/password.py`` logs only that a hash was stored.

Vendor-verbatim: adopters copy this file byte-identical into their own ``src/``
beside ``src/password.py`` (manifest key ``security_routes``, which requires
``password``). FastAPI is imported only inside :func:`security_router`.
"""

# No ``from __future__ import annotations``: FastAPI reads the handler's
# annotations at runtime, and ``Request`` is imported inside the factory.
# Python 3.9 stays supported: ``Optional[X]`` not ``X | None``.
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any, Optional

from src import password

if TYPE_CHECKING:
    from fastapi import APIRouter

PATH = "/api/security/password"
# Long enough for any passphrase; the cap keeps a request from buying a long hash.
MAX_LENGTH = 1024


def validation_error(body: Any) -> Optional[str]:
    """Why ``body`` is not a usable ``{"password": ...}``; None when it is."""
    if not isinstance(body, dict) or not isinstance(body.get("password"), str):
        return "send a JSON object with a password string"
    if not body["password"]:
        return "the password must not be empty"
    if len(body["password"]) > MAX_LENGTH:
        return f"the password must be at most {MAX_LENGTH} characters"
    return None


def security_router(
    *,
    guard: Callable[..., Any],
    restart_needed: Callable[[], bool],
    legacy: Callable[[], str] = lambda: "",
    path: Optional[Path] = None,
) -> "APIRouter":
    """``GET``/``POST /api/security/password`` behind ``guard``; see the module docstring.

    ``path`` is the hash file, for a test; the app leaves it out, so
    ``APP_PASSWORD_FILE`` or ``config/app_password.json`` applies as for its login.
    """
    from fastapi import APIRouter, Depends, HTTPException, Request, Response
    from starlette.concurrency import run_in_threadpool

    router = APIRouter(dependencies=[Depends(guard)])

    @router.get(PATH)
    def password_status(response: Response) -> dict[str, bool]:
        response.headers["Cache-Control"] = "no-store"
        return {"configured": password.is_configured(legacy=legacy(), path=path)}

    @router.post(PATH)
    async def set_app_password(request: Request, response: Response) -> dict[str, bool]:
        try:
            body = await request.json()
        except ValueError:
            body = None
        problem = validation_error(body)
        if problem:
            raise HTTPException(status_code=422, detail=problem)
        # The hash takes a few tenths of a second by design, so it runs off the event loop.
        await run_in_threadpool(password.set_password, body["password"], path)
        response.headers["Cache-Control"] = "no-store"
        return {"restart_needed": bool(restart_needed())}

    return router

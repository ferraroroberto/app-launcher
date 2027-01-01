"""``GET /api/google/connection``: what the Google connection settings row shows.

The server half of ``app/webapp/static/_vendored/access/google-connection/``. The app
declares its connections in code, each with its own token path, the scopes it
needs and the consent command its README gives:

    from src.google_connection_routes import GoogleConnection, google_connection_router
    from src.google_oauth import GMAIL_READONLY

    app.include_router(google_connection_router(
        [GoogleConnection(
            id="gmail",
            label="Gmail",
            token_path=GMAIL_TOKEN_PATH,
            scopes=(GMAIL_READONLY,),
            consent_command=r".venv\\Scripts\\python.exe -m src.google_oauth "
                            r"--token data\\gmail_token.json --scope gmail.readonly",
        )],
        guard=require_auth,   # the dependency the app's other private routes use
    ))

**No secret leaves the process.** A reply holds the state, the masked account,
the short scope names, the last successful use and the declared consent command.
The token, its path and the status function's own detail text are never sent;
the detail goes to the log.

**Auth belongs to the app.** ``guard`` is required, so the route cannot be
mounted open by leaving it out: even a masked account is private.

Each request makes one live call to Google per connection, so the page asks when
Settings opens, never on a poll.

Vendor-verbatim: adopters copy this file byte-identical into their own ``src/``
beside ``src/google_oauth/`` (manifest key ``google_connection_routes``, which
requires ``google_oauth``). FastAPI is imported only inside
:func:`google_connection_router`.
"""

# No ``from __future__ import annotations``: FastAPI reads the handler's
# annotations at runtime, and ``Response`` is imported inside the factory.
import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from src.google_oauth import CONNECTED, connection_status

if TYPE_CHECKING:
    from fastapi import APIRouter

logger = logging.getLogger(__name__)

_SCOPE_PREFIX = "https://www.googleapis.com/auth/"


@dataclass(frozen=True)
class GoogleConnection:
    """One Google grant the app holds, declared in code."""

    id: str
    label: str
    token_path: Path
    scopes: tuple[str, ...]
    consent_command: str


def connection_payload(connection: GoogleConnection, **probe: Any) -> dict[str, Any]:
    """One connection as the row reads it. ``probe`` goes to ``connection_status`` (fakes in a test)."""
    status = connection_status(connection.token_path, connection.scopes, **probe)
    if status.state != CONNECTED:
        logger.info("ℹ️ Google connection %s is %s: %s", connection.id, status.state, status.detail)
    return {
        "id": connection.id,
        "label": connection.label,
        "state": status.state,
        "account": status.account,
        "scopes": [scope.removeprefix(_SCOPE_PREFIX) for scope in status.scopes],
        "last_success": status.last_success.isoformat() if status.last_success else None,
        "consent_command": connection.consent_command,
    }


def google_connection_router(
    connections: Sequence[GoogleConnection],
    *,
    guard: Callable[..., Any],
    **probe: Any,
) -> "APIRouter":
    """A router serving ``GET /api/google/connection`` behind ``guard``."""
    from fastapi import APIRouter, Depends, Response

    declared = tuple(connections)
    ids = [connection.id for connection in declared]
    if not declared or len(set(ids)) != len(ids):
        raise ValueError("declare at least one Google connection, each with its own id")
    router = APIRouter(dependencies=[Depends(guard)])

    # A plain `def`: the probe blocks on the network, so it runs off the event loop.
    @router.get("/api/google/connection")
    def google_connection(response: Response) -> dict[str, Any]:
        response.headers["Cache-Control"] = "no-store"
        return {"connections": [connection_payload(connection, **probe) for connection in declared]}

    return router

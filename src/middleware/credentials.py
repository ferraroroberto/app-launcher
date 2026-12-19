"""Credential checks shared by the HTTP middleware and the WebSocket gates."""

from __future__ import annotations

from typing import Any, Mapping, Optional

from fastapi import Request, WebSocket

from src.auth import api_tokens, url_tickets
from src.auth.api_tokens import constant_time_equals


def credential_accepted(cfg: Any, presented: str, method: str, path: str) -> bool:
    """Does ``presented`` satisfy either credential class *for this request*?

    The yes/no form of the gate, for callers that only need the verdict —
    today the ticket mint (``POST /api/auth/ticket``), which re-checks the
    caller's header credential against the path the ticket will open.
    :meth:`BearerTokenMiddleware.dispatch` deliberately keeps its own
    longer-form version of these same steps: it has to tell a scope
    rejection (403, with the reason in the body) apart from a bad
    credential (401), and it stamps the matched token onto the request.
    Keep the two in step — this is the accept rule they must agree on.

    Callers must first decide that a credential is *required* (see
    :func:`credential_required`) — this answers only whether the one
    presented is good here.

    ``method`` / ``path`` are not optional: a minted token may be job-scoped,
    and scope is per-request. Accepting a match without re-checking scope
    would let a Stream Deck token — deliberately narrowed to one job's run
    endpoint — reach anything else that shares this check.
    """
    token = (getattr(cfg, "auth_token", "") or "").strip()
    if presented and token and constant_time_equals(presented, token):
        return True
    minted = getattr(cfg, "api_tokens", None) or []
    match = api_tokens.find_match(presented, minted)
    if match is None:
        return False
    return api_tokens.scope_rejection(match, method, path) is None


def credential_required(cfg: Any) -> bool:
    """True when *either* credential class is configured.

    A config holding only minted ``api_tokens`` must not be an open gate —
    the legacy ``auth_token`` being empty is not "auth is off".
    """
    token = (getattr(cfg, "auth_token", "") or "").strip()
    minted = getattr(cfg, "api_tokens", None) or []
    return bool(token or minted)


def presented_credential(request: Request) -> str:
    """The bearer the caller sent in the ``Authorization`` header.

    Never the query string: a URL is kept in history, logs and ``Referer``
    headers, so a reusable credential must not ride in one. A URL that
    cannot carry a header carries a single-use ticket instead
    (:func:`redeem_url_ticket`).
    """
    auth_header = request.headers.get("authorization", "")
    if auth_header.lower().startswith("bearer "):
        return auth_header[7:].strip()
    return ""


def redeem_url_ticket(
    app_state: Any, query: Mapping[str, str], path: str,
) -> Optional[url_tickets.Ticket]:
    """Spend the ``?ticket=`` on this URL; its record when it is good for ``path``."""
    store: Optional[url_tickets.TicketStore] = getattr(app_state, "url_tickets", None)
    if store is None:
        return None
    return store.redeem((query.get(url_tickets.QUERY_PARAM) or "").strip(), path)


def ws_ticket(websocket: WebSocket) -> Optional[url_tickets.Ticket]:
    """The ticket a remote WebSocket handshake carries, spent on the way.

    ``None`` when there is none, it is spent, expired or for another path,
    or when no credential is configured: with remote access off a ticket
    minted before it was turned off opens nothing.
    """
    if not credential_required(websocket.app.state.webapp_config):
        return None
    return redeem_url_ticket(websocket.app.state, websocket.query_params, websocket.url.path)

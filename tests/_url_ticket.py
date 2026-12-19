"""Mint a URL ticket the way the page does, for tests that open a gated URL.

A test that used to put ``?token=`` (and ``?tt=``) on a WebSocket or GET URL
asks ``POST /api/auth/ticket`` with those values as headers instead, from a
tailnet address so the bearer gate actually applies, and puts the ticket on
the URL. A refused mint yields ``""``, so the URL then carries no ticket and
the gate under test refuses it, exactly as a page whose mint failed would.
"""

from __future__ import annotations

from starlette.testclient import TestClient

# A tailnet (CGNAT) address: the mint must not ride the loopback bypass.
MINT_HOST = "100.101.102.103"


def mint_ticket(app, path: str, token: str = "", tt: str = "") -> str:
    """A single-use ticket for ``path``, or ``""`` when the mint is refused."""
    headers = {}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    if tt:
        headers["X-Terminal-Token"] = tt
    client = TestClient(app, client=(MINT_HOST, 50000))
    resp = client.post("/api/auth/ticket", json={"path": path}, headers=headers)
    if resp.status_code != 200:
        return ""
    return resp.json()["ticket"]


def with_ticket(app, path: str, token: str = "", tt: str = "", query: str = "") -> str:
    """``path`` with a freshly minted ticket (if any) and extra ``query`` appended."""
    params = [query] if query else []
    ticket = mint_ticket(app, path, token, tt)
    if ticket:
        params.append(f"ticket={ticket}")
    return path + ("?" + "&".join(params) if params else "")

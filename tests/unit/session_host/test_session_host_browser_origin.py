"""The session-host refuses a request a browser page sent.

It binds loopback, but a page open in this PC's browser can still reach a
loopback port, and a browser always names an ``Origin`` on a socket handshake
and on a cross-site write. Its callers (the webapp's proxy, the PC mirror
window) are Python clients that send none, so an ``Origin`` is refused on both
protocols before any session is looked up.
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from app.webapp.session_host import server

_PAGE = {"Origin": "https://another-site.example"}


def test_a_browser_pages_http_request_is_refused():
    client = TestClient(server.app)

    resp = client.post("/sessions", headers=_PAGE, content="{}")

    assert resp.status_code == 403
    assert client.get("/sessions", headers=_PAGE).status_code == 403


def test_a_caller_without_an_origin_is_served():
    client = TestClient(server.app)

    assert client.get("/healthz").status_code == 200


def test_a_browser_pages_socket_is_refused_before_the_session_is_looked_up():
    client = TestClient(server.app)

    with pytest.raises(WebSocketDisconnect) as refused:
        with client.websocket_connect("/sessions/no-such-sid/ws", headers=_PAGE):
            pass

    assert refused.value.code == 4403

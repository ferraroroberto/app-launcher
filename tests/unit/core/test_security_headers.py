"""Every HTTP response carries the browser-hardening headers (rule security-headers).

The page keeps its token in localStorage, so a page another site frames is a
one-tap target: framing is the launcher's own origin only. No CSP is added,
since a served PDF must carry none, and a route's own header is never
overwritten.
"""

import pytest
from fastapi import FastAPI, WebSocket
from fastapi.responses import PlainTextResponse
from starlette.testclient import TestClient

from src.middleware.security_headers import SECURITY_HEADERS, SecurityHeadersMiddleware


def _client() -> TestClient:
    app = FastAPI()
    app.add_middleware(SecurityHeadersMiddleware)

    @app.get("/plain")
    async def plain() -> PlainTextResponse:
        return PlainTextResponse("ok")

    @app.get("/own-header")
    async def own_header() -> PlainTextResponse:
        return PlainTextResponse("ok", headers={"Referrer-Policy": "no-referrer"})

    @app.websocket("/ws")
    async def ws(websocket: WebSocket) -> None:
        await websocket.accept()
        await websocket.send_text("hi")
        await websocket.close()

    return TestClient(app)


@pytest.mark.parametrize(("name", "value"), SECURITY_HEADERS)
def test_every_response_carries_the_header(name, value):
    assert _client().get("/plain").headers[name] == value


def test_a_routes_own_header_wins():
    headers = _client().get("/own-header").headers
    assert headers["referrer-policy"] == "no-referrer"
    assert headers["x-frame-options"] == "SAMEORIGIN"


def test_no_content_security_policy_is_added():
    assert "content-security-policy" not in _client().get("/plain").headers


def test_websocket_passes_through():
    with _client().websocket_connect("/ws") as ws:
        assert ws.receive_text() == "hi"


@pytest.mark.parametrize("path", ["/", "/api/status"])
def test_the_live_app_sends_them_on_pages_and_refusals(path):
    from app.webapp import server

    remote = TestClient(server.app, client=("192.168.1.50", 50000), raise_server_exceptions=False)
    headers = remote.get(path).headers
    assert headers["x-frame-options"] == "SAMEORIGIN"
    assert headers["x-content-type-options"] == "nosniff"
    assert headers["referrer-policy"] == "same-origin"

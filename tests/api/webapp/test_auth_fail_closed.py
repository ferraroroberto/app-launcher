"""Auth fails closed, and loopback trust never covers proxied traffic.

The webapp binds every interface so the phone reaches it over the tailnet, so
two things must hold: a caller that is not the PC itself needs a credential
even when none is configured (no credential means remote access is off, not
open), and a request a reverse proxy on this PC forwards over loopback is not
the PC, whichever loopback address it arrives from.
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from src.middleware import trust

TOKEN = "synthetic-token"
LOOPBACK_V4 = ("127.0.0.1", 50000)
LOOPBACK_V6 = ("::1", 50000)
TAILNET = ("100.64.0.5", 50000)
PROXY_HEADERS = [
    {"x-forwarded-for": "100.64.0.5"},
    {"forwarded": "for=100.64.0.5"},
    {"x-real-ip": "100.64.0.5"},
    {"tailscale-user-login": "someone@example.com"},
    {"tailscale-funnel-request": "?1"},
]


@pytest.mark.parametrize("headers", PROXY_HEADERS, ids=lambda h: next(iter(h)))
@pytest.mark.parametrize("host", ["127.0.0.1", "::1", "localhost"])
def test_proxied_loopback_request_is_never_the_pc(host, headers):
    assert trust.is_pc_itself(host, headers) is False


@pytest.mark.parametrize("headers", PROXY_HEADERS, ids=lambda h: next(iter(h)))
@pytest.mark.parametrize("peer", [LOOPBACK_V4, LOOPBACK_V6], ids=["v4", "v6"])
def test_proxied_loopback_request_needs_the_token(webapp_client, peer, headers):
    _, app, _ = webapp_client
    app.state.webapp_config.auth_token = TOKEN
    proxied = TestClient(app, client=peer, headers=headers)

    assert proxied.get("/api/config").status_code == 401
    ok = proxied.get("/api/config", headers={"Authorization": f"Bearer {TOKEN}"})
    assert ok.status_code == 200


def test_proxied_loopback_request_cannot_open_passkey_enrollment(webapp_client):
    _, app, _ = webapp_client
    app.state.webapp_config.auth_token = TOKEN
    proxied = TestClient(
        app, client=LOOPBACK_V6,
        headers={"x-forwarded-for": "100.64.0.5", "Authorization": f"Bearer {TOKEN}"},
    )

    assert proxied.post("/api/webauthn/enroll/window", json={}).status_code == 403


def test_no_credential_configured_refuses_remote_callers(webapp_client):
    _, app, _ = webapp_client
    app.state.webapp_config.auth_token = ""
    remote = TestClient(app, client=TAILNET)

    refused = remote.get("/api/config")
    assert refused.status_code == 403
    assert "no access token" in refused.json()["detail"]
    # The page shell and health probe stay reachable, so the phone can say why.
    assert remote.get("/healthz").status_code == 200
    assert TestClient(app, client=LOOPBACK_V4).get("/api/config").status_code == 200


def test_no_credential_configured_refuses_remote_websockets(webapp_client):
    _, app, _ = webapp_client
    app.state.webapp_config.auth_token = ""
    remote = TestClient(app, client=TAILNET)

    with pytest.raises(WebSocketDisconnect) as closed:
        with remote.websocket_connect("/api/jobs/demo/runs/demo/stream") as socket:
            socket.receive_json()
    assert closed.value.code == 4401


def test_tailnet_caller_with_the_token_is_served(webapp_client):
    _, app, _ = webapp_client
    app.state.webapp_config.auth_token = TOKEN
    phone = TestClient(app, client=TAILNET)

    assert phone.get("/api/config").status_code == 401
    ok = phone.get("/api/config", headers={"Authorization": f"Bearer {TOKEN}"})
    assert ok.status_code == 200

"""POST /api/login — password→token exchange + auth gate behaviour, and
``/api/security/password``: set in Settings, then sign in with it.

The bearer middleware skips loopback callers (server.py:267) but the
FastAPI ``TestClient`` reports its client host as ``"testclient"``, NOT
``127.0.0.1`` — so the middleware runs in these tests. That's the point:
we want to validate the gate, not bypass it.
"""

from __future__ import annotations

import logging

import pytest
from fastapi.testclient import TestClient

from src import password
from src.auth import api_tokens
from src.webapp_config import load_webapp_config


class TestLogin:
    def test_503_when_no_password_configured(self, webapp_client):
        client, _, _ = webapp_client
        resp = client.post("/api/login", json={"password": "anything"})
        # Default config has no auth_password — endpoint refuses to mint
        # a token. 503 distinguishes "not configured" from "bad password".
        assert resp.status_code == 503

    def test_503_when_password_set_but_no_token(self, webapp_client):
        client, app, _ = webapp_client
        app.state.webapp_config.auth_password = "hunter2"
        app.state.webapp_config.auth_token = ""
        resp = client.post("/api/login", json={"password": "hunter2"})
        assert resp.status_code == 503

    def test_401_on_wrong_password(self, webapp_client):
        client, app, _ = webapp_client
        app.state.webapp_config.auth_password = "hunter2"
        app.state.webapp_config.auth_token = "secret-token"
        resp = client.post("/api/login", json={"password": "wrong"})
        assert resp.status_code == 401

    def test_200_with_token_on_correct_password(self, webapp_client):
        client, app, _ = webapp_client
        app.state.webapp_config.auth_password = "hunter2"
        app.state.webapp_config.auth_token = "secret-token"
        resp = client.post("/api/login", json={"password": "hunter2"})
        assert resp.status_code == 200
        assert resp.json() == {"token": "secret-token"}

    def test_stored_hash_replaces_the_legacy_password(self, webapp_client, tmp_path, monkeypatch):
        monkeypatch.setenv(password.ENV_VAR, str(tmp_path / "app_password.json"))
        client, app, _ = webapp_client
        app.state.webapp_config.auth_password = "hunter2"
        app.state.webapp_config.auth_token = "secret-token"
        password.set_password("43214321")
        assert client.post("/api/login", json={"password": "43214321"}).status_code == 200
        assert client.post("/api/login", json={"password": "hunter2"}).status_code == 401

    def test_stored_hash_alone_is_configured(self, webapp_client, tmp_path, monkeypatch):
        monkeypatch.setenv(password.ENV_VAR, str(tmp_path / "app_password.json"))
        client, app, _ = webapp_client
        app.state.webapp_config.auth_token = "secret-token"
        password.set_password("pässwörd")
        assert client.post("/api/login", json={"password": "pässwörd"}).json() == {"token": "secret-token"}


class TestBearerGate:
    """Sanity-check that turning on the token actually gates other endpoints."""

    def test_authed_endpoint_401_without_token(self, webapp_client):
        client, app, _ = webapp_client
        app.state.webapp_config.auth_token = "secret-token"
        resp = client.get("/api/config")  # not in _AUTH_EXEMPT
        assert resp.status_code == 401

    def test_authed_endpoint_ok_with_bearer_header(self, webapp_client):
        client, app, _ = webapp_client
        app.state.webapp_config.auth_token = "secret-token"
        resp = client.get(
            "/api/config",
            headers={"Authorization": "Bearer secret-token"},
        )
        assert resp.status_code == 200

    def test_a_valid_token_in_the_query_string_is_refused(self, webapp_client):
        """No route reads a reusable credential from a URL."""
        client, app, _ = webapp_client
        app.state.webapp_config.auth_token = "secret-token"
        # A client of its own, so the fixture's header does not ride along.
        resp = TestClient(app).get("/api/config?token=secret-token")
        assert resp.status_code == 401

    def test_healthz_always_exempt(self, webapp_client):
        client, app, _ = webapp_client
        app.state.webapp_config.auth_token = "secret-token"
        resp = client.get("/healthz")
        assert resp.status_code == 200


# The route is the vendored src/security_routes.py; what is this app's own, and
# pinned here, is how it is mounted: the guard, the legacy value, no restart.
_ROUTE = "/api/security/password"
_AUTH = {"Authorization": "Bearer secret-token"}
_NEW = "correct horse 4821"


@pytest.fixture()
def signed_in(webapp_client, tmp_path, monkeypatch):
    monkeypatch.setenv(password.ENV_VAR, str(tmp_path / "app_password.json"))
    client, app, _ = webapp_client
    app.state.webapp_config.auth_token = "secret-token"
    return client, app


def test_set_then_sign_in_without_a_restart(signed_in, caplog):
    client, _ = signed_in
    caplog.set_level(logging.DEBUG)
    assert client.get(_ROUTE, headers=_AUTH).json() == {"configured": False}

    resp = client.post(_ROUTE, json={"password": _NEW}, headers=_AUTH)
    assert (resp.status_code, resp.json()) == (200, {"restart_needed": False, "access_token_created": False})

    assert client.get(_ROUTE, headers=_AUTH).json() == {"configured": True}
    assert client.post("/api/login", json={"password": _NEW}).json() == {"token": "secret-token"}
    assert client.post("/api/login", json={"password": "wrong"}).status_code == 401
    assert _NEW not in caplog.text


def test_the_old_plaintext_password_counts_as_set(signed_in):
    client, app = signed_in
    app.state.webapp_config.auth_password = "hunter2"
    assert client.get(_ROUTE, headers=_AUTH).json() == {"configured": True}


def test_who_cannot_set_it(signed_in):
    client, app = signed_in
    record, raw = api_tokens.mint_token("automation", "*")
    app.state.webapp_config.api_tokens = [record]
    body = {"password": _NEW}

    assert client.post(_ROUTE, json=body).status_code == 401
    minted = {"Authorization": f"Bearer {raw}"}
    assert client.post(_ROUTE, json=body, headers=minted).status_code == 403
    plain = dict(_AUTH, **{"Content-Type": "text/plain"})
    assert client.post(_ROUTE, content=b'{"password": "x"}', headers=plain).status_code == 415
    assert not password.is_configured()


def test_the_first_password_creates_the_access_token(signed_in, caplog):
    client, app = signed_in
    caplog.set_level(logging.DEBUG)
    app.state.webapp_config.auth_token = ""
    # With no token only this PC reaches the app, so the save comes from loopback.
    this_pc = TestClient(app, client=("127.0.0.1", 50000))
    phone = TestClient(app)
    assert phone.post("/api/login", json={"password": _NEW}).status_code == 503

    resp = this_pc.post(_ROUTE, json={"password": _NEW})
    assert (resp.status_code, resp.json()) == (200, {"restart_needed": False, "access_token_created": True})

    token = app.state.webapp_config.auth_token
    assert token and token not in resp.text and token not in caplog.text
    assert load_webapp_config().auth_token == token
    assert phone.post("/api/login", json={"password": _NEW}).json() == {"token": token}


def test_an_existing_access_token_is_kept(signed_in):
    client, app = signed_in
    resp = client.post(_ROUTE, json={"password": _NEW}, headers=_AUTH)
    assert resp.json()["access_token_created"] is False
    assert app.state.webapp_config.auth_token == "secret-token"


def test_a_password_saved_on_a_loopback_start_needs_a_restart(signed_in, monkeypatch):
    """Started with no password the server listens on this PC only, so the first one opens it to the phone on the next start."""
    client, _ = signed_in
    monkeypatch.setenv("LAUNCHER_BIND_STATE", "no-password")
    resp = client.post(_ROUTE, json={"password": _NEW}, headers=_AUTH)
    assert resp.json()["restart_needed"] is True

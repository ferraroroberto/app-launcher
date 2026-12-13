"""``/api/security/password``: set in Settings, then sign in with it.

The route is the vendored ``src/security_routes.py``; what is this app's own,
and pinned here, is how it is mounted: the guard, the legacy value and that no
restart is needed. ``TestClient`` is not loopback, so the auth middleware runs.
"""

from __future__ import annotations

import logging

import pytest

from src import password
from src.auth import api_tokens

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
    assert (resp.status_code, resp.json()) == (200, {"restart_needed": False})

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

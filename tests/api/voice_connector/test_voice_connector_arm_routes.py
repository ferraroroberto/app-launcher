"""The voice connector's arm and disarm routes: terminal-grade like the
switch, refused over Cloudflare and to the connector itself, and the window
they open shown on the sheet's read. Also the project-keyed past
conversations route the connector reads, which is terminal-grade too."""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from src.middleware import terminal_gate
from src.middleware.routes import terminal_guard_level
from src.voice_connector import armed


@pytest.fixture(autouse=True)
def _armed_file(tmp_path, monkeypatch):
    monkeypatch.setattr(armed, "ARMED_FILE", tmp_path / "voice-connector-armed.json")


@pytest.fixture
def _from_this_pc(monkeypatch):
    from src import middleware
    monkeypatch.setattr(
        middleware.trust, "LOOPBACK_HOSTS",
        frozenset({"testclient", "127.0.0.1", "::1", "localhost"}),
    )


@pytest.fixture
def _from_the_tailnet(monkeypatch):
    from src import middleware
    monkeypatch.setattr(middleware.trust, "LOOPBACK_HOSTS", frozenset({"127.0.0.1", "::1"}))
    monkeypatch.setattr(middleware.trust, "client_in_tailnet", lambda host, allow: True)


@pytest.mark.parametrize("path", ["/api/voice-connector/arm", "/api/voice-connector/disarm",
                                  "/api/claude-code/projects/demo/resume-sessions"])
def test_the_routes_take_the_passkey(path):
    assert terminal_guard_level(path) == "passkey"


@pytest.mark.parametrize("path", ["/api/voice-connector/arm", "/api/voice-connector/disarm"])
def test_a_caller_off_the_tailnet_is_refused(webapp_client, path):
    client, _, _ = webapp_client
    assert client.post(path).status_code == 403
    assert armed.seconds_left() == 0


@pytest.fixture
def _passkey(monkeypatch, webapp_client):
    """The passkey gate configured; only ``good-token`` is a valid unlock."""
    _client, app, _ = webapp_client
    gate_cls = MagicMock()
    gate_cls.configured.return_value = True
    monkeypatch.setattr(terminal_gate, "WebAuthnGate", gate_cls)
    gate = MagicMock()
    gate.valid_terminal_token.side_effect = lambda tok: tok == "good-token"
    app.state.webauthn_gate = gate


def test_a_tailnet_caller_needs_the_passkey(webapp_client, _from_the_tailnet, _passkey):
    client, _, _ = webapp_client
    assert client.post("/api/voice-connector/arm").status_code == 401
    assert armed.seconds_left() == 0
    resp = client.post("/api/voice-connector/arm", headers={"X-Terminal-Token": "good-token"})
    assert resp.status_code == 200 and armed.seconds_left() > 0


def test_a_request_through_cloudflare_is_refused_even_from_this_pc(webapp_client, _from_this_pc):
    client, _, _ = webapp_client
    resp = client.post("/api/voice-connector/arm", headers={"cf-ray": "abc123-AMS"})
    assert resp.status_code == 403 and armed.seconds_left() == 0


def test_the_connector_cannot_arm_itself(webapp_client, _from_this_pc):
    client, _, _ = webapp_client
    resp = client.post("/api/voice-connector/arm", headers={"X-Launcher-Origin": "voice"})
    assert resp.status_code == 403 and armed.seconds_left() == 0


def test_arm_and_disarm_from_this_pc_show_on_the_sheet(webapp_client, _from_this_pc, monkeypatch):
    from src.voice_connector import switches
    monkeypatch.setattr(switches, "listening", lambda port: None)
    monkeypatch.setattr(switches, "public_host", lambda port: None)
    client, _, _ = webapp_client
    arm = client.post("/api/voice-connector/arm").json()
    assert arm["armed"] is True and arm["seconds_left"] > 11 * 3600
    assert client.get("/api/voice-connector").json()["armed"]["armed"] is True
    assert client.post("/api/voice-connector/disarm").json()["armed"] is False
    assert client.get("/api/voice-connector").json()["armed"] == {
        "armed": False, "seconds_left": 0, "armed_until": None}

"""Settings › Security › Voice connector routes: the passkey gate on a switch,
the read, and a switch round trip into the saved config."""

from __future__ import annotations

from typing import Any, List

import pytest

from src.middleware.routes import terminal_guard_level
from src.voice_connector import switches


@pytest.fixture
def _bypass_gate(monkeypatch):
    from src import middleware
    monkeypatch.setattr(
        middleware.trust, "LOOPBACK_HOSTS",
        frozenset({"testclient", "127.0.0.1", "::1", "localhost"}),
    )


def test_only_the_switch_takes_the_passkey() -> None:
    assert terminal_guard_level("/api/voice-connector/switch") == "passkey"
    assert terminal_guard_level("/api/voice-connector/settings") == "passkey"
    assert terminal_guard_level("/api/voice-connector") is None


def test_a_remote_switch_without_the_tailnet_is_refused(webapp_client, monkeypatch) -> None:
    called: List[Any] = []
    monkeypatch.setattr(switches, "apply", lambda *a, **k: called.append(a))
    client, _, _ = webapp_client
    resp = client.post("/api/voice-connector/switch", json={"target": "master", "on": True})
    assert resp.status_code == 403 and called == []


def test_the_sheet_is_read(webapp_client, monkeypatch) -> None:
    monkeypatch.setattr(switches, "listening", lambda port: None)
    monkeypatch.setattr(switches, "public_host", lambda port: None)
    client, _, _ = webapp_client
    body = client.get("/api/voice-connector").json()
    assert body["enabled"] is False and [v["id"] for v in body["vendors"]] == ["claude", "grok", "chatgpt", "gemini"]


def test_a_switch_from_this_pc_saves_the_block(webapp_client, _bypass_gate, monkeypatch) -> None:
    monkeypatch.setattr(switches, "confirm", lambda block, **k: True)
    client, app, _ = webapp_client
    resp = client.post("/api/voice-connector/switch", json={"target": "grok", "on": True})
    assert resp.status_code == 200 and resp.json()["confirmed"] is None
    assert app.state.webapp_config.voice_connector["vendors"] == {"grok": True}
    resp = client.post("/api/voice-connector/switch", json={"target": "master", "on": False})
    assert resp.json()["confirmed"] is True
    from src.webapp_config import load_webapp_config
    saved = load_webapp_config().voice_connector
    assert saved == {"vendors": {"grok": True}, "enabled": False}


@pytest.mark.parametrize("body", [{}, {"target": "master"}, {"target": 3, "on": True}, {"target": "master", "on": "yes"}])
def test_a_bad_body_is_refused(webapp_client, _bypass_gate, body) -> None:
    client, _, _ = webapp_client
    assert client.post("/api/voice-connector/switch", json=body).status_code == 422


def test_an_unknown_switch_is_404(webapp_client, _bypass_gate) -> None:
    client, _, _ = webapp_client
    assert client.post("/api/voice-connector/switch", json={"target": "siri", "on": True}).status_code == 404


def test_a_setting_from_this_pc_is_saved_and_read_back(webapp_client, _bypass_gate, monkeypatch) -> None:
    monkeypatch.setattr(switches, "listening", lambda port: None)
    monkeypatch.setattr(switches, "public_host", lambda port: None)
    client, app, _ = webapp_client
    resp = client.post("/api/voice-connector/settings", json={"key": "reply_timeout_s", "value": 120})
    assert resp.status_code == 200 and resp.json()["value"] == 120
    assert app.state.webapp_config.voice_connector == {"reply_timeout_s": 120}
    assert client.get("/api/voice-connector").json()["settings"]["reply_timeout_s"] == 120
    assert client.post("/api/voice-connector/settings", json={"key": "reply_timeout_s", "value": 999}).status_code == 422


def test_the_connector_cannot_change_its_own_settings(webapp_client, _bypass_gate) -> None:
    client, app, _ = webapp_client
    resp = client.post("/api/voice-connector/settings", json={"key": "owner_email", "value": "x@example.test"},
                       headers={"X-Launcher-Origin": "voice"})
    assert resp.status_code == 403 and "owner_email" not in app.state.webapp_config.voice_connector

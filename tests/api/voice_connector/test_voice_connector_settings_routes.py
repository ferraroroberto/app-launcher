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


_IDENTITY = {"access_audience": "aud-tag-1234", "owner_email": "owner@example.test"}


def _quiet(monkeypatch) -> None:
    monkeypatch.setattr(switches, "listening", lambda port: None)
    monkeypatch.setattr(switches, "public_host", lambda port: None)


def test_a_token_only_remote_read_gets_the_identity_masked(webapp_client, monkeypatch) -> None:
    from src.webapp_config import update_webapp_config
    _quiet(monkeypatch)
    client, app, _ = webapp_client
    app.state.webapp_config = update_webapp_config(voice_connector=dict(_IDENTITY))
    body = client.get("/api/voice-connector").json()
    assert body["settings_masked"] is True
    assert body["settings"]["access_audience"] == "***"
    assert body["settings"]["owner_email"] == "o***@example.test"
    assert "aud-tag-1234" not in str(body) and "owner@" not in str(body)


def test_a_read_from_this_pc_gets_the_identity(webapp_client, _bypass_gate, monkeypatch) -> None:
    from src.webapp_config import update_webapp_config
    _quiet(monkeypatch)
    client, app, _ = webapp_client
    app.state.webapp_config = update_webapp_config(voice_connector=dict(_IDENTITY))
    body = client.get("/api/voice-connector").json()
    assert body["settings_masked"] is False
    assert body["settings"]["access_audience"] == "aud-tag-1234"
    assert body["settings"]["owner_email"] == "owner@example.test"


def test_batching_turns_off_by_the_quick_route_and_on_only_in_settings(webapp_client) -> None:
    """The quick off needs no passkey and only turns batching off; the Chief
    sheet's switch turns it back on, and the voice list shows each value."""
    from src.webapp_config import load_webapp_config
    client, app, overrides = webapp_client
    assert terminal_guard_level("/api/voice-connector/batching-off") is None
    assert client.get("/api/config").json()["chief_voice_batch_confirm"] is True
    assert client.post("/api/voice-connector/batching-off").json() == {"on": False}
    assert load_webapp_config(overrides["tmp_webapp_cfg_path"]).chief_voice_batch_confirm is False
    voice = {i["key"]: i for i in client.get("/api/config/chief-explainer").json()["voice"]}
    assert voice["chief_voice_batch_confirm"]["text"].endswith("off")
    assert client.post("/api/config", json={"chief_voice_batch_confirm": True}).status_code == 200
    assert app.state.webapp_config.chief_voice_batch_confirm is True
    assert client.post("/api/config", json={"chief_voice_batch_confirm": "false"}).status_code == 400

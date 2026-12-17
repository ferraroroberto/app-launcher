"""Settings › Security › Tunnels routes: the passkey gate on a switch, the reads, a round trip."""

from __future__ import annotations

from typing import Any, Dict, List

import pytest

import src.tunnels as tunnels
from src.middleware.routes import terminal_guard_level
from src.tunnels import events


@pytest.fixture
def _bypass_gate(monkeypatch):
    from src import middleware
    monkeypatch.setattr(
        middleware.trust, "LOOPBACK_HOSTS",
        frozenset({"testclient", "127.0.0.1", "::1", "localhost"}),
    )


def test_only_the_switch_takes_the_passkey() -> None:
    assert terminal_guard_level("/api/security/tunnels/photo-app") == "passkey"
    for read in ("/api/security/tunnels", "/api/security/tunnels/log",
                 "/api/security/tunnels/photo-app/cloudflared-log"):
        assert terminal_guard_level(read) is None


def test_a_remote_switch_without_the_tailnet_is_refused(webapp_client, monkeypatch) -> None:
    called: List[Any] = []
    monkeypatch.setattr(tunnels, "set_switch", lambda *a, **k: called.append(a))
    client, _, _ = webapp_client
    resp = client.post("/api/security/tunnels/photo-app", json={"on": True})
    assert resp.status_code == 403 and called == []


def test_the_list_and_log_are_read(webapp_client, monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(tunnels, "describe", lambda: {"tunnels": [], "process_list": "ok", "default_minutes": 120})
    monkeypatch.setattr(events, "LOG_FILE", tmp_path / "tunnel_log.jsonl")
    events.record("on", "photo-app", "this PC")
    client, _, _ = webapp_client
    assert client.get("/api/security/tunnels").json()["process_list"] == "ok"
    log = client.get("/api/security/tunnels/log").json()
    assert log["retention_days"] == 90 and log["events"][0]["tunnel"] == "photo-app"
    assert client.get("/api/security/tunnels/nope/cloudflared-log").status_code == 404


def test_a_switch_from_this_pc_passes_its_body_and_actor(webapp_client, _bypass_gate, monkeypatch) -> None:
    seen: Dict[str, Any] = {}

    def fake(tunnel_id, on, actor, minutes, **kwargs):
        seen.update(id=tunnel_id, on=on, actor=actor, minutes=minutes, notify=kwargs.get("notify"))
        return {"id": tunnel_id, "state": "on", "confirmed": True, "until": "2026-12-17T22:00:00+00:00"}

    monkeypatch.setattr(tunnels, "set_switch", fake)
    client, _, _ = webapp_client
    resp = client.post("/api/security/tunnels/photo-app", json={"on": True, "minutes": 120})
    assert resp.status_code == 200 and resp.json()["confirmed"] is True
    assert seen["id"] == "photo-app" and seen["on"] is True and seen["minutes"] == 120
    assert seen["actor"] == "this PC" and callable(seen["notify"])


@pytest.mark.parametrize("body", [{}, {"on": "yes"}, {"on": True, "minutes": "2h"}, {"on": True, "minutes": True}])
def test_a_bad_body_is_refused(webapp_client, _bypass_gate, body) -> None:
    client, _, _ = webapp_client
    assert client.post("/api/security/tunnels/photo-app", json=body).status_code == 422


def test_a_refused_switch_carries_its_status(webapp_client, _bypass_gate, monkeypatch) -> None:
    def refuse(*_a, **_k):
        raise tunnels.TunnelError(409, "always on")

    monkeypatch.setattr(tunnels, "set_switch", refuse)
    client, _, _ = webapp_client
    resp = client.post("/api/security/tunnels/app-launcher", json={"on": False})
    assert resp.status_code == 409 and resp.json()["detail"] == "always on"

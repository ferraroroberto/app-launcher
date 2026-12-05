"""Settings › Notifications routes: the passkey gate, the public worker, a
device's round trip and the worktree's refusal."""

from __future__ import annotations

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

from src import instance_role, web_push
from src.web_push import crypto


@pytest.fixture
def _bypass_gate(monkeypatch):
    from src import middleware
    monkeypatch.setattr(
        middleware.trust, "LOOPBACK_HOSTS",
        frozenset({"testclient", "127.0.0.1", "::1", "localhost"}),
    )


def _subscription():
    raw = ec.generate_private_key(ec.SECP256R1()).public_key().public_bytes(
        serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
    return {"endpoint": "https://push.example.test/send/abc",
            "keys": {"p256dh": crypto.b64url(raw), "auth": crypto.b64url(b"0123456789abcdef")}}


def test_routes_are_passkey_gated_and_the_worker_is_public(webapp_client):
    from src.middleware import _terminal_guard_level
    for path in ("/api/web-push/subscribe", "/api/web-push/unsubscribe",
                 "/api/web-push/prefs", "/api/web-push/device"):
        assert _terminal_guard_level(path) == "passkey"
    client, _, _ = webapp_client
    assert client.post("/api/web-push/subscribe", json={}).status_code == 403
    worker = client.get("/push-sw.js")
    assert worker.status_code == 200 and "notificationclick" in worker.text
    assert "caches" not in worker.text and "'fetch'" not in worker.text


def test_a_device_subscribes_changes_a_switch_and_leaves(webapp_client, _bypass_gate, monkeypatch):
    monkeypatch.setattr(instance_role, "canonical_instance", lambda: (True, "canonical"))
    client, _, _ = webapp_client
    status = client.get("/api/web-push").json()
    assert status["sends"] is True and len(crypto.b64url_decode(status["public_key"])) == 65
    sub = _subscription()
    resp = client.post("/api/web-push/subscribe", json={"subscription": sub})
    assert resp.status_code == 200 and resp.json()["prefs"]["kinds"]["lane_merged"] is False
    resp = client.post("/api/web-push/prefs", json={"endpoint": sub["endpoint"], "kinds": {"lane_merged": True}})
    assert resp.json()["prefs"]["kinds"]["lane_merged"] is True
    assert client.post("/api/web-push/device", json={"endpoint": sub["endpoint"]}).json()["subscribed"] is True
    assert client.post("/api/web-push/unsubscribe", json={"endpoint": sub["endpoint"]}).json()["removed"] is True
    assert client.post("/api/web-push/prefs", json={"endpoint": sub["endpoint"]}).status_code == 404
    assert client.post("/api/web-push/subscribe", json={"subscription": {"endpoint": "x"}}).status_code == 400


def test_status_names_why_a_worktree_sends_nothing(webapp_client, monkeypatch):
    monkeypatch.setattr(instance_role, "canonical_instance", lambda: (False, "linked-worktree"))
    client, _, _ = webapp_client
    body = client.get("/api/web-push").json()
    assert body["sends"] is False and body["reason"] == "linked-worktree"
    assert body["public_key"] is None and not web_push.CONFIG_FILE.exists()

"""Settings › Security › Voice connector › Memory: the routes that read,
add and delete the owner's standing notes take the passkey, refuse the
connector itself and a request through Cloudflare, and say a refusal (too
long, a secret, a full memory, an unreadable file) instead of hiding it."""

from __future__ import annotations

import pytest

from src.middleware.routes import terminal_guard_level
from src.voice_connector import memory

NOTE = "chief means the fleet's chief session"


@pytest.fixture(autouse=True)
def _memory_file(tmp_path, monkeypatch):
    monkeypatch.setattr(memory, "MEMORY_FILE", tmp_path / "voice-connector-memory.json")


@pytest.fixture
def _from_this_pc(monkeypatch):
    from src import middleware
    monkeypatch.setattr(
        middleware.trust, "LOOPBACK_HOSTS",
        frozenset({"testclient", "127.0.0.1", "::1", "localhost"}),
    )


@pytest.mark.parametrize("path", ["/api/voice-connector/memory", "/api/voice-connector/memory/delete"])
def test_the_memory_routes_take_the_passkey(path):
    assert terminal_guard_level(path) == "passkey"


def test_a_caller_off_the_tailnet_is_refused(webapp_client):
    client, _, _ = webapp_client
    assert client.get("/api/voice-connector/memory").status_code == 403
    assert client.post("/api/voice-connector/memory", json={"text": NOTE}).status_code == 403
    assert memory.notes() == []


def test_add_list_and_delete_from_this_pc(webapp_client, _from_this_pc):
    client, _, _ = webapp_client
    assert client.get("/api/voice-connector/memory").json() == {
        "notes": [], "max_notes": memory.MAX_NOTES, "max_chars": memory.MAX_CHARS}
    saved = client.post("/api/voice-connector/memory", json={"text": f"  {NOTE} "}).json()
    assert saved["text"] == NOTE
    assert [n["text"] for n in client.get("/api/voice-connector/memory").json()["notes"]] == [NOTE]
    assert client.post("/api/voice-connector/memory/delete", json={"id": saved["id"]}).json()["text"] == NOTE
    assert memory.notes() == []
    assert client.post("/api/voice-connector/memory/delete", json={"id": saved["id"]}).status_code == 404


@pytest.mark.parametrize("text", ["", "x" * (memory.MAX_CHARS + 1), "the password is hunter22"])
def test_a_refused_note_is_said_and_not_saved(webapp_client, _from_this_pc, text):
    client, _, _ = webapp_client
    resp = client.post("/api/voice-connector/memory", json={"text": text})
    assert resp.status_code == 422 and resp.json()["detail"]
    assert memory.notes() == []


def test_a_full_memory_refuses_one_more(webapp_client, _from_this_pc):
    client, _, _ = webapp_client
    for i in range(memory.MAX_NOTES):
        memory.add(f"note {i}")
    resp = client.post("/api/voice-connector/memory", json={"text": NOTE})
    assert resp.status_code == 422 and "limit" in resp.json()["detail"]


def test_an_unreadable_file_is_503_not_an_empty_memory(webapp_client, _from_this_pc):
    client, _, _ = webapp_client
    memory.MEMORY_FILE.write_text("[1, 2", encoding="utf-8")
    assert client.get("/api/voice-connector/memory").status_code == 503
    assert client.post("/api/voice-connector/memory", json={"text": NOTE}).status_code == 503


def test_the_connector_cannot_change_the_notes(webapp_client, _from_this_pc):
    client, _, _ = webapp_client
    voice = {"X-Launcher-Origin": "voice"}
    assert client.post("/api/voice-connector/memory", json={"text": NOTE}, headers=voice).status_code == 403
    assert client.get("/api/voice-connector/memory", headers=voice).status_code == 403
    assert memory.notes() == []


def test_a_request_through_cloudflare_is_refused_even_from_this_pc(webapp_client, _from_this_pc):
    client, _, _ = webapp_client
    resp = client.post("/api/voice-connector/memory", json={"text": NOTE}, headers={"cf-ray": "abc123-AMS"})
    assert resp.status_code == 403 and memory.notes() == []

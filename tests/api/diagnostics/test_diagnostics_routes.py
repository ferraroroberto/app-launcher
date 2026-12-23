"""GET /api/diagnostics/*: the incident list, the log window and their gate."""

from __future__ import annotations

import json
from datetime import datetime, timezone

import pytest

from src.middleware.routes import terminal_guard_level
from src.monitoring import heal_incidents, log_window
from tests._pc_trust import treat_testclient_as_pc


@pytest.fixture
def client(webapp_client, monkeypatch):
    treat_testclient_as_pc(monkeypatch)
    return webapp_client[0]


def test_every_read_needs_the_passkey():
    for path in ("/api/diagnostics/incidents", "/api/diagnostics/log", "/api/diagnostics/lane-trail"):
        assert terminal_guard_level(path) == "passkey"


def test_the_list_is_newest_first_and_an_unreadable_one_is_not_an_empty_one(client):
    assert client.get("/api/diagnostics/incidents").json() == {"incidents": [], "error": ""}
    for hour in ("01", "02"):
        heal_incidents.save(heal_incidents.Incident(
            f"2026-01-01T{hour}:00:00", "why", "down", 3, evidence={"before the restart": {"log": ["a line"]}}))
    body = client.get("/api/diagnostics/incidents").json()
    assert body["incidents"][0]["cause"] == "Cause unknown: not recorded"
    assert "a line" not in str(body)
    assert [row["at"][11:13] for row in body["incidents"]] == ["02", "01"]
    heal_incidents.STORE.write_text("[1]", encoding="utf-8")
    assert client.get("/api/diagnostics/incidents").json()["error"]


def test_the_log_is_served_for_an_offered_window_only(client, tmp_path, monkeypatch):
    monkeypatch.setattr(log_window, "LOG_DIR", tmp_path)
    (tmp_path / "watchdog.log").write_text(f"{datetime.now():%Y-%m-%dT%H:%M:%S} hello\n", encoding="utf-8")
    resp = client.get("/api/diagnostics/log", params={"minutes": 15})
    assert resp.status_code == 200 and "[watchdog]" in resp.text and "hello" in resp.text
    assert client.get("/api/diagnostics/log", params={"minutes": 7}).status_code == 400


def test_the_lane_trail_reads_the_configured_files_over_the_window_asked_for(client, tmp_path, monkeypatch):
    monkeypatch.setattr(log_window, "LOG_DIR", tmp_path)
    inbox, registry = tmp_path / "chief-inbox", tmp_path / "chief-managed.json"
    inbox.mkdir()
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    registry.write_text(json.dumps({"s1": {"repo": "demo", "number": 12, "agent": "pi", "dispatched_at": now}}))
    cfg = client.app.state.webapp_config
    monkeypatch.setattr(cfg, "chief_inbox_dir", str(inbox))
    monkeypatch.setattr(cfg, "chief_managed_file", str(registry))
    body = client.get("/api/diagnostics/lane-trail", params={"minutes": 15}).json()
    assert body["minutes"] == 15 and body["built_at"]
    assert [(lane["lane"], lane["cause"]) for lane in body["lanes"]] == [("demo#12", "unknown")]
    assert client.get("/api/diagnostics/lane-trail").json()["minutes"] == 60
    assert client.get("/api/diagnostics/lane-trail", params={"minutes": 7}).status_code == 400

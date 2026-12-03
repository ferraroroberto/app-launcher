"""Usage origins: every event and session open is counted under who made it.

Pins the classification rules, that a scripted burst moves none of the owner's
figures, that rows written before origins read as ``unknown``, and that the
vendored log's own table and privacy shape are unchanged. Every value is
invented.
"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone

import pytest

from src.usage.origin import classify, launch_origin
from src.usage.origin_log import OriginUsageLog, record_session_open
from src.usage.origin_report import origin_report
from src.usage_log import UsageLog, parse_batch

_TOKEN = "invented-bearer"
_SESSION = "3f2b8c1e-0d4a-4b6f-9c2e-1a2b3c4d5e6f"
_PAGE = {"user-agent": "Mozilla/5.0 (invented)", "sec-fetch-site": "same-origin"}
_PHONE_PAGE = {**_PAGE, "user-agent": "Mozilla/5.0 (iPhone) Mobile"}
_OFF_PC = "100.64.0.9"


@pytest.fixture
def usage_env(tmp_path, monkeypatch):
    """Point the runtime-data dir at a temp dir before the app is built."""
    data_dir = tmp_path / "runtime-data"
    monkeypatch.setenv("APP_LAUNCHER_DATA_DIR", str(data_dir))
    return data_dir / "usage.sqlite3"


@pytest.mark.parametrize(
    "client_host, headers, presented, expected",
    [
        ("127.0.0.1", _PAGE, "", "owner"),
        (_OFF_PC, _PHONE_PAGE, _TOKEN, "owner"),
        # Plain HTTP off the PC sends no Sec-Fetch-Site; the POST has Origin.
        (_OFF_PC, {"user-agent": "Mozilla/5.0", "origin": "http://invented"}, _TOKEN, "owner"),
        # Off the PC with no login, or with another credential.
        (_OFF_PC, _PAGE, "", "unknown"),
        (_OFF_PC, _PAGE, "invented-api-token", "unknown"),
        # A script on the PC is not the owner, nor is a cross-site request.
        ("127.0.0.1", {"user-agent": "Python-urllib/3"}, "", "unknown"),
        ("127.0.0.1", {**_PAGE, "sec-fetch-site": "cross-site"}, "", "unknown"),
        # Through the public tunnel a loopback address is not the PC.
        ("127.0.0.1", {**_PAGE, "cf-ray": "invented"}, "", "unknown"),
        ("127.0.0.1", {"user-agent": "Mozilla/5.0 HeadlessChrome"}, "", "test"),
        ("127.0.0.1", {**_PAGE, "x-launcher-origin": "job"}, "", "job"),
        ("127.0.0.1", {"x-launcher-origin": "chief"}, "", "chief"),
        # Declaring yourself never makes you the owner.
        (_OFF_PC, {**_PAGE, "x-launcher-origin": "owner"}, _TOKEN, "unknown"),
    ],
)
def test_classify(client_host, headers, presented, expected):
    assert classify(client_host, headers, presented, _TOKEN) == expected


def test_a_session_the_app_opens_itself_is_a_job():
    assert launch_origin(None, _TOKEN) == "job"


def _post(client, headers, events):
    body = {"session_id": _SESSION, "device_class": "desktop", "os_class": "windows",
            "events": events}
    return client.post("/api/usage/events", json=body, headers=headers)


def test_a_scripted_burst_moves_none_of_your_figures(usage_env, webapp_client):
    client, app, _ = webapp_client
    app.state.webapp_config.auth_token = _TOKEN
    login = {"Authorization": f"Bearer {_TOKEN}"}
    mine = {**login, **_PAGE}
    assert _post(client, mine, [{"kind": "view", "id": "apps"}]).json()["accepted"] == 1
    burst = [{"kind": "view", "id": "jobs"}, {"kind": "tap", "id": "chief-answers.done"}] * 10
    _post(client, {**mine, "x-launcher-origin": "test"}, burst)
    _post(client, login, [{"kind": "view", "id": "board"}])

    def summary(query: str = "") -> dict:
        return client.get(f"/api/usage/summary?days=1{query}", headers=login).json()

    assert (summary()["scope"], summary()["views"]) == ("you", {"apps": 1})
    assert summary("&scope=scripted")["views"] == {"jobs": 10}
    assert summary("&scope=unknown")["views"] == {"board": 1}
    assert summary("&scope=lanes")["events"] == 0
    time = client.get("/api/usage/time?days=1&by=view&scope=lanes", headers=login).json()
    assert (time["total_minutes"], time["scope"]) == (0, "lanes")

    report = client.get("/api/usage/origins", headers=login).json()
    used = {m["id"]: m["total"] for m in report["scopes"]["you"]["most_used"]}
    assert used == {"board-answers": 0, "chat": 0, "apps": 1}
    assert report["scopes"]["scripted"]["activity"]["taps"] == 10
    assert report["unknown"] == {"events": 1, "sessions_opened": 0}


def test_rows_from_before_origins_read_as_unknown(usage_env, webapp_client):
    client, _, _ = webapp_client
    batch = parse_batch(
        b'{"session_id": "abcdefgh-old", "device_class": "phone", "os_class": "ios",'
        b' "events": [{"kind": "view", "id": "board"}]}'
    )
    usage_env.parent.mkdir(parents=True, exist_ok=True)
    UsageLog(usage_env).record(batch)

    # A file with no companion table yet, then with one.
    for _ in range(2):
        assert client.get("/api/usage/summary").json()["events"] == 0
        assert client.get("/api/usage/summary?scope=unknown").json()["views"]["board"] >= 1
        OriginUsageLog(usage_env, "owner")._connect().close()


def test_a_pruned_event_takes_its_origin_with_it(tmp_path):
    db = tmp_path / "usage.sqlite3"
    batch = parse_batch(
        b'{"session_id": "abcdefgh-cap", "device_class": "phone", "os_class": "ios",'
        b' "events": [{"kind": "view", "id": "board"}]}'
    )
    log = OriginUsageLog(db, "owner")
    log.record(batch, now=datetime.now(timezone.utc) - timedelta(days=400))
    log.record(batch)
    conn = sqlite3.connect(db)
    try:
        ids = [r[0] for r in conn.execute("SELECT id FROM events")]
        assert [r[0] for r in conn.execute("SELECT event_id FROM event_origins")] == ids
        assert "origin" not in [r[1] for r in conn.execute("PRAGMA table_info(events)")]
    finally:
        conn.close()


def test_session_opens_are_counted_per_scope(tmp_path):
    db = tmp_path / "usage.sqlite3"
    for origin, device in (("owner", "phone"), ("owner", "desktop"), ("lane", "desktop"),
                           ("unknown", "desktop")):
        record_session_open(db, origin, device)

    report = origin_report(db, 30)

    you = report["scopes"]["you"]["sessions"]
    assert (you["total"], you["phone_share"], you["per_day"]) == (2, 0.5, 2.0)
    assert len(you["peak_hours"]) >= 1
    assert report["scopes"]["lanes"]["sessions"]["by_origin"] == {"lane": 1}
    assert report["scopes"]["scripted"]["sessions"]["total"] == 0
    assert report["unknown"]["sessions_opened"] == 1


def test_no_log_yet_is_all_zero_and_creates_nothing(tmp_path):
    db = tmp_path / "usage.sqlite3"
    report = origin_report(db, 30)
    assert report["log_exists"] is False and report["counting_since"] is None
    assert report["scopes"]["you"]["sessions"]["total"] == 0
    assert not db.exists()

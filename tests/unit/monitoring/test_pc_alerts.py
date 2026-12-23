"""Clearing a PC load alert: it goes, a new one shows, and nothing unread is ever OK."""
from __future__ import annotations

import pytest

from src.clients import hub_health as hh
from src.monitoring import pc_alerts

_NOW = 1_800_000_000.0
_DAY = 86400.0


@pytest.fixture(autouse=True)
def _fresh():
    hh.reset()
    yield
    hh.reset()


def _event(ts: float = _NOW - 60, level: str = "act") -> dict:
    return {"level": level, "kind": "system", "metric": "tcpip_4231", "value": 4231, "ts": ts,
            "reason": "Windows logged TCP ran out of ephemeral ports", "fix": "Find the burst"}


def _percent(level: str = "act") -> dict:
    return {"level": level, "kind": "system", "metric": "commit_percent", "value": 93.0,
            "reason": "Memory commit 93%", "fix": "Reboot"}


def _process(pid: int) -> dict:
    return {"level": "watch", "kind": "process", "metric": "handles", "process": "example.exe", "pid": pid,
            "value": 349_000, "reason": "example.exe at 349 k handles", "fix": "Restart example.exe"}


_PROBE = {"level": "unknown", "kind": "probe", "metric": "disk", "reason": "The disk probe failed", "fix": None}


def _body(*findings: dict) -> dict:
    rank = {"ok": 0, "unknown": 1, "watch": 2, "act": 3}
    verdict = max((f["level"] for f in findings), key=rank.__getitem__, default="ok")
    return {"verdict": verdict, "reason": findings[0]["reason"] if findings else "No pressure found",
            "findings": list(findings)}


def _reading(*findings: dict) -> dict:
    return hh.parse(_body(*findings))


def _clear_all(reading: dict) -> None:
    for alert in pc_alerts.view(reading)["alerts"]:
        pc_alerts.clear(reading, alert["id"])


def _verdict(reading: dict, now: float = _NOW) -> str:
    pc_alerts.observe(reading, now)
    return pc_alerts.view(reading)["verdict"]


def test_a_cleared_alert_leaves_and_the_verdict_drops_to_what_remains():
    reading = _reading(_event(), _percent("watch"), _process(7))
    before = pc_alerts.view(reading)
    assert (before["verdict"], len(before["alerts"])) == ("act", 3)
    pc_alerts.clear(reading, before["alerts"][0]["id"])
    after = pc_alerts.view(reading)
    # A restart fix wins, as in the hub, so the sheet can still offer it.
    assert (after["verdict"], after["reason"], after["fix"]) == (
        "watch", "Memory commit 93% (+1 more)", "Restart example.exe")
    assert [a["reason"] for a in after["alerts"]] == ["Memory commit 93%", "example.exe at 349 k handles"]
    assert after["still_over"] == []


@pytest.mark.parametrize("seen, later, new", [
    ([_event()], [_event()], False),
    ([_event()], [_event(_NOW + 5), _event()], True),
    ([_event(level="watch")], [_event(level="act")], True),
    ([_percent("watch")], [_percent("watch")], False),
    ([_percent("act")], [_percent("watch")], False),
    ([_percent("watch")], [_percent("act")], True),
    ([_process(7)], [_process(8)], True),
])
def test_only_a_new_event_or_a_worse_level_shows_again(seen, later, new):
    _clear_all(_reading(*seen))
    reading = _reading(*later)
    assert _verdict(reading) == (reading["verdict"] if new else "ok")


def test_a_live_condition_is_named_while_over_and_shows_on_its_next_crossing():
    over = _reading(_percent())
    _clear_all(over)
    assert pc_alerts.view(over)["still_over"] == ["Memory commit 93%"]
    assert _verdict(_reading()) == "ok"
    assert _verdict(over) == "act"


def test_a_cleared_event_that_leaves_a_reading_and_comes_back_stays_cleared():
    event = _reading(_event())
    _clear_all(event)
    assert _verdict(_reading()) == "ok"
    assert _verdict(event) == "ok"
    pc_alerts.observe(_reading(), _NOW + 30 * _DAY)  # old clears do not pile up
    assert pc_alerts._read() == {}


def test_what_could_not_be_read_is_never_ok_and_drops_no_clear():
    partly = _reading(_percent(), _PROBE)
    _clear_all(partly)
    got = pc_alerts.view(partly)
    assert (got["verdict"], got["why"], got["reason"]) == ("unknown", "hub", "The disk probe failed")
    assert _verdict(hh._unknown("unreachable", "down")) == "unknown"
    assert _verdict(_reading(_percent())) == "ok"  # still the crossing that was cleared
    # A verdict no finding explains keeps its level.
    assert pc_alerts.view({**_reading(_percent()), "findings": [], "verdict": "act"})["verdict"] == "act"
    odd = {**_reading(_percent("watch")), "verdict": "act"}
    assert pc_alerts.view(odd)["verdict"] == "act"


def test_a_level_this_app_does_not_know_is_not_ok():
    odd = {**_percent(), "level": ["act"], "metric": "new"}
    reading = hh.parse({"verdict": "act", "reason": "r", "findings": [_percent(), odd]})
    _clear_all(reading)
    assert pc_alerts.view(reading)["verdict"] == "unknown"


def test_a_damaged_file_shows_the_alert():
    reading = _reading(_event())
    _clear_all(reading)
    assert _verdict(reading) == "ok"
    pc_alerts.CLEARED_FILE.write_text("{", encoding="utf-8")
    assert _verdict(reading) == "act"


def test_a_long_sentence_from_the_hub_is_cut_to_a_row():
    long = {**_event(), "reason": "TCP ran out of ephemeral ports; " + "holder " * 200}
    assert len(pc_alerts.view(_reading(long))["alerts"][0]["reason"]) == 240


def test_the_route_clears_one_alert_and_only_the_window_forgets_it(webapp_client, monkeypatch):
    client, app, _ = webapp_client
    app.state.webapp_config.llm_hub_url = "http://hub.test"
    served = {"body": _body(_percent())}
    monkeypatch.setattr(hh._loopback_http, "request", lambda *a, **k: served["body"])
    alert = client.get("/api/system/health").json()["alerts"][0]
    assert client.post("/api/system/health/clear", json={}).status_code == 400
    assert client.post("/api/system/health/clear", json={"id": "gone"}).status_code == 409
    body = client.post("/api/system/health/clear", json={"id": alert["id"]}).json()
    assert (body["verdict"], body["alerts"], body["still_over"]) == ("ok", [], ["Memory commit 93%"])
    # The chief's feed and the night restart read this one.
    assert hh.read("http://hub.test")["verdict"] == "act"
    # A launcher restart keeps the clear: only the file carries it over.
    hh.reset()
    assert client.get("/api/system/health").json()["verdict"] == "ok"
    # The hub's own read is what notices the drop, with no page asking.
    for findings in ((), (_percent(),)):
        hh.invalidate()
        served["body"] = _body(*findings)
        hh.read("http://hub.test")
    assert client.get("/api/system/health").json()["verdict"] == "act"


def test_a_clear_that_cannot_be_saved_says_so_and_keeps_the_alert(webapp_client, monkeypatch):
    client, app, _ = webapp_client
    app.state.webapp_config.llm_hub_url = "http://hub.test"
    monkeypatch.setattr(hh._loopback_http, "request", lambda *a, **k: _body(_percent()))

    def _refuse(*_a, **_k):
        raise PermissionError("denied")

    monkeypatch.setattr(pc_alerts, "atomic_write_json", _refuse)
    assert client.post("/api/system/health/clear", json={"id": "commit_percent"}).status_code == 500
    assert client.get("/api/system/health").json()["verdict"] == "act"

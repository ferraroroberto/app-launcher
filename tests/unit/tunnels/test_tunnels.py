"""src/tunnels: which tunnels exist, their live state, the switch, expiry and the log."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Dict, List

import pytest

import src.tunnels as tunnels
from src.tunnels import catalog, events, switch

NOW = datetime(2026, 12, 17, 20, 0, tzinfo=timezone.utc)


def _app(root: Path, name: str, *, tunnel: bool = True) -> Path:
    folder = root / name
    (folder / "webapp").mkdir(parents=True)
    if tunnel:
        (folder / "webapp" / "cloudflared.yml").write_text(
            f"ingress:\n  - hostname: {name}.example.com\n    service: http://localhost:1\n", encoding="utf-8")
    return folder


@pytest.fixture
def fleet(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Dict[str, Path]:
    apps = {name: _app(tmp_path, name) for name in ("photo-app", "quiz-app")}
    apps["no-tunnel"] = _app(tmp_path, "no-tunnel", tunnel=False)
    launcher = _app(tmp_path / "home", "app-launcher")
    registry = tmp_path / "apps.json"
    registry.write_text(json.dumps({"scan_root": str(tmp_path), "apps": [
        {"id": f"{n}-tray", "name": n, "kind": "tray", "bat_path": str(p / "tray.bat")}
        for n, p in apps.items()
    ]}), encoding="utf-8")
    monkeypatch.setattr(catalog, "PROJECT_ROOT", launcher)
    real = catalog.list_tunnels
    monkeypatch.setattr(catalog, "list_tunnels", lambda registry_path=None: real(registry))
    monkeypatch.setattr(events, "LOG_FILE", tmp_path / "tunnel_log.jsonl")
    apps["app-launcher"] = launcher
    return apps


class FakeLive:
    """A process list the test controls: ``up`` holds tunnel ids with a cloudflared."""

    def __init__(self, up: List[str], complete: bool = True) -> None:
        self.up = set(up)
        self.complete = complete

    def read(self) -> catalog.LiveState:
        by = {t.key: catalog.Proc(100 + i, NOW.timestamp())
              for i, t in enumerate(catalog.list_tunnels()) if t.id in self.up}
        return catalog.LiveState(by, self.complete)


def _live(monkeypatch: pytest.MonkeyPatch, live: FakeLive) -> FakeLive:
    monkeypatch.setattr(catalog, "live_state", live.read)
    return live


def test_every_folder_with_a_config_is_a_tunnel_and_the_launcher_is_always_on(fleet) -> None:
    found = catalog.list_tunnels()
    assert [(t.id, t.always_on) for t in found] == [
        ("app-launcher", True), ("photo-app", False), ("quiz-app", False)]
    assert found[1].hostname == "photo-app.example.com"


def test_describe_reads_state_from_the_process_list(fleet, monkeypatch) -> None:
    _live(monkeypatch, FakeLive(["app-launcher", "quiz-app"]))
    rows = {r["id"]: r for r in tunnels.describe(NOW)["tunnels"]}
    assert rows["app-launcher"]["state"] == "on" and rows["app-launcher"]["by"] == "tray boot (always on)"
    assert rows["quiz-app"]["state"] == "on" and rows["quiz-app"]["switched_on"] is False
    assert rows["photo-app"]["state"] == "off"


def test_a_partial_process_list_reads_unknown_never_off(fleet, monkeypatch) -> None:
    _live(monkeypatch, FakeLive(["app-launcher"], complete=False))
    body = tunnels.describe(NOW)
    rows = {r["id"]: r for r in body["tunnels"]}
    assert body["process_list"] == "unknown"
    assert rows["photo-app"]["state"] == "unknown" and rows["app-launcher"]["state"] == "on"


def test_switch_on_writes_the_app_switch_logs_notifies_and_confirms(fleet, monkeypatch) -> None:
    live = _live(monkeypatch, FakeLive([]))
    pushed = []

    def tray_follows(_s: float) -> None:
        if switch.wanted(switch.read(fleet["photo-app"] / "webapp" / "tunnel_switch.json"), NOW):
            live.up.add("photo-app")

    res = tunnels.set_switch("photo-app", True, "this PC", 120, now=NOW, sleep=tray_follows,
                             notify=lambda t, actor, until: pushed.append((t.id, actor, until)))
    until = (NOW + timedelta(hours=2)).isoformat(timespec="seconds")
    assert res == {"id": "photo-app", "state": "on", "confirmed": True, "until": until}
    data = json.loads((fleet["photo-app"] / "webapp" / "tunnel_switch.json").read_text(encoding="utf-8"))
    assert data["on"] is True and data["until"] == until and data["by"] == "this PC"
    assert pushed == [("photo-app", "this PC", until)]
    assert events.recent()[0] == {"at": NOW.isoformat(timespec="seconds"), "tunnel": "photo-app",
                                  "event": "on", "actor": "this PC", "until": until}


def test_switch_off_is_confirmed_once_the_process_is_gone(fleet, monkeypatch) -> None:
    live = _live(monkeypatch, FakeLive(["photo-app"]))
    res = tunnels.set_switch("photo-app", False, "this PC", now=NOW,
                             sleep=lambda _s: live.up.discard("photo-app"))
    assert res["state"] == "off" and res["confirmed"] is True
    assert switch.read(fleet["photo-app"] / "webapp" / "tunnel_switch.json")["on"] is False
    assert events.recent()[0]["event"] == "off"


def test_a_switch_the_tray_never_follows_is_not_confirmed(fleet, monkeypatch) -> None:
    _live(monkeypatch, FakeLive([]))
    monkeypatch.setattr(tunnels, "CONFIRM_SECONDS", 0.0)
    res = tunnels.set_switch("photo-app", True, "this PC", 60, now=NOW, sleep=lambda _s: None)
    assert res["confirmed"] is False and res["state"] == "off"


@pytest.mark.parametrize("tid, on, minutes, status", [
    ("app-launcher", False, None, 409),
    ("nope", True, None, 404),
    ("photo-app", True, 1, 400),
    ("photo-app", True, 25 * 60, 400),
])
def test_refused_switches(fleet, monkeypatch, tid, on, minutes, status) -> None:
    _live(monkeypatch, FakeLive([]))
    with pytest.raises(tunnels.TunnelError) as err:
        tunnels.set_switch(tid, on, "this PC", minutes, now=NOW, sleep=lambda _s: None)
    assert err.value.status == status
    assert not (fleet["app-launcher"] / "webapp" / "tunnel_switch.json").exists()


def test_expiry_switches_off_only_a_passed_timer(fleet) -> None:
    switch.write(fleet["photo-app"] / "webapp" / "tunnel_switch.json", on=True,
                 until=(NOW - timedelta(minutes=1)).isoformat(), actor="this PC", now=NOW)
    switch.write(fleet["quiz-app"] / "webapp" / "tunnel_switch.json", on=True,
                 until=(NOW + timedelta(minutes=1)).isoformat(), actor="this PC", now=NOW)
    assert tunnels.expire_due(NOW) == ["photo-app"]
    assert switch.read(fleet["photo-app"] / "webapp" / "tunnel_switch.json")["on"] is False
    assert switch.read(fleet["quiz-app"] / "webapp" / "tunnel_switch.json")["on"] is True
    assert [(e["tunnel"], e["event"], e["actor"]) for e in events.recent()] == [
        ("photo-app", "expired", tunnels.ACTOR_TIMER)]
    assert tunnels.expire_due(NOW) == []  # already off: logged once


@pytest.mark.parametrize("data, on", [
    (None, False), ({"on": True}, True), ({"on": "true"}, False),
    ({"on": True, "until": "2026-12-17T21:00:00+00:00"}, True),
    ({"on": True, "until": "2026-12-17T19:00:00+00:00"}, False),
    ({"on": True, "until": "2026-12-17T21:00:00"}, False),
    ({"on": True, "until": "soon"}, False),
])
def test_switch_reading_matches_the_apps(data, on) -> None:
    assert switch.wanted(data, NOW) is on


def test_the_log_keeps_90_days(fleet) -> None:
    events.record("on", "photo-app", "this PC", now=NOW - timedelta(days=91))
    events.record("off", "photo-app", "this PC", now=NOW - timedelta(days=89))
    assert events.prune(NOW) == 1
    assert [e["event"] for e in events.recent()] == ["off"]


def test_cloudflared_tail_reads_the_apps_log_wherever_it_keeps_it(fleet) -> None:
    t = catalog.find("quiz-app")
    assert events.cloudflared_tail(t) == {"found": False, "lines": []}
    logs = fleet["quiz-app"] / "data" / "logs"
    logs.mkdir(parents=True)
    (logs / "cloudflared.log").write_text("\n".join(f"line {i}" for i in range(200)), encoding="utf-8")
    tail = events.cloudflared_tail(t)
    assert tail["found"] and len(tail["lines"]) == events.TAIL_LINES and tail["lines"][-1] == "line 199"


def test_an_unreadable_cloudflared_log_is_reported_without_the_path(fleet, monkeypatch) -> None:
    log = fleet["quiz-app"] / "data" / "logs" / "cloudflared.log"
    log.parent.mkdir(parents=True)
    log.write_text("x", encoding="utf-8")

    def refuse(path, *args, **kwargs):
        raise PermissionError(13, "Permission denied", str(path))

    tunnel = catalog.find("quiz-app")
    monkeypatch.setattr(events.Path, "open", refuse)
    tail = events.cloudflared_tail(tunnel)
    assert tail == {"found": False, "lines": [], "error": "the log could not be read"}


def test_live_state_matches_a_process_by_its_config_argument(fleet, monkeypatch) -> None:
    config = str(fleet["photo-app"] / "webapp" / "cloudflared.yml")

    class P:
        def __init__(self, pid, name, cmd):
            self.pid, self.info, self._cmd = pid, {"name": name}, cmd

        def cmdline(self):
            return self._cmd

        def create_time(self):
            return 1.0

    procs = [P(1, "python.exe", ["python", "--config", config]),
             P(2, "cloudflared.exe", ["cloudflared", "tunnel", "--config", config, "run"])]
    monkeypatch.setattr(catalog.psutil, "process_iter", lambda _attrs: iter(procs))
    live = catalog.live_state()
    assert live.complete and live.find(catalog.find("photo-app")) == catalog.Proc(2, 1.0)
    assert live.find(catalog.find("quiz-app")) is None

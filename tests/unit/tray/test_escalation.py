"""The forced restart: when it runs, what it records and alerts, and what it leaves alone."""

from __future__ import annotations

import asyncio
import json
import os
import socket
import subprocess
import sys
import threading
import time
from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import List

import pytest

from app.tray import tray
from app.tray.self_heal import RestartBudget, SelfHealer
from app.tray.watchdog import RespawnGuard, process_identity
from app.webapp import manager as manager_mod
from app.webapp.bind import BIND_STATE_ENV
from app.webapp.manager import (
    HEALTH_ANSWERING,
    HEALTH_BOUND_NOT_ANSWERING,
    HEALTH_DOWN,
    WebappManager,
    WebappManagerConfig,
)
from src import self_update
from src.desktop import prevent_lock
from src.monitoring import (
    failure_evidence,
    heal_incidents,
    log_window,
    network_check,
    webapp_stderr,
)
from src.self_update import SYNC_FAILED, SYNC_INSTALLED, SyncResult
from src.subprocess_flags import NO_WINDOW
from src.webapp_config import load_webapp_config
from tests.unit.core.test_self_heal import _FakeManager, _ProcessTable, _tray

PROBE_S = 60.0
_REAL_ALERT = tray._alert  # before the suite-wide stub replaces it


class _Rig:
    """The tray over a fake webapp, probed once a minute on a fake clock."""

    def __init__(self, monkeypatch, tmp_path, health: str) -> None:
        self.table = _ProcessTable()
        self.manager = _FakeManager([health])
        self.alerts: List[tuple] = []
        self.failures = 3
        self.log_path = tmp_path / "webapp" / "watchdog.log"
        monkeypatch.setattr(tray, "WATCHDOG_LOG", self.log_path)
        monkeypatch.setattr(tray, "_notify", lambda *_a: None)
        monkeypatch.setattr(tray, "_alert", lambda *a: self.alerts.append(a))
        monkeypatch.setattr(tray, "_reclaim_port", lambda _port: None)
        monkeypatch.setattr(tray, "stop_process_tree", self.table.stop_tree)
        self.app = _tray(self.manager, monkeypatch, [], self.table)
        for part in (self.app.webapp_healer, self.app.escalation):
            part._log = tray._wd_log
        self.app.watchdog = SimpleNamespace(rearm=lambda: None)
        real_start = self.manager.start

        def start(wait: bool = True):
            status = real_start(wait)
            self.table.alive.add(self.manager.pids[-1])
            return status

        self.manager.start = start
        self.manager.child_pid = lambda: next((p for p in self.manager.pids[-1:] if p in self.table.alive), None)

    def probe_until(self, minutes: float) -> None:
        while self.table.now < minutes * PROBE_S:
            self.app._heal_webapp(self.failures)
            self.failures += 1
            self.table.now += PROBE_S

    @property
    def log(self) -> str:
        return self.log_path.read_text(encoding="utf-8")


def test_a_webapp_silent_after_its_restart_is_forced_once_and_alerted_once(monkeypatch, tmp_path):
    rig = _Rig(monkeypatch, tmp_path, HEALTH_BOUND_NOT_ANSWERING)
    rig.probe_until(120)

    assert rig.log.count("FORCE-RESTART webapp (first restart did not help in 5 min: unknown") == 1
    assert "FORCE-RESTART webapp stopped pid 101, started pid 102" in rig.log
    assert len(rig.alerts) == 1 and "still not answering" in rig.alerts[0][1]
    (incident,) = heal_incidents.load()
    assert (incident.outcome, incident.pid_stopped, incident.pid_started) == (heal_incidents.NOT_BACK, 101, 102)
    # Only pids this tray launched were ever stopped.
    assert set(rig.table.stopped) <= set(rig.manager.pids)

    rig.app._on_webapp_recover()
    assert heal_incidents.load()[0].outcome == heal_incidents.CAME_BACK
    assert len(rig.alerts) == 1


def test_a_restart_that_raises_is_forced_at_once_and_reported_when_back(monkeypatch, tmp_path):
    rig = _Rig(monkeypatch, tmp_path, HEALTH_DOWN)
    healthy_start, raised = rig.manager.start, []

    def start(wait: bool = True):
        if not raised:
            raised.append(1)
            raise OSError(10013, "socket is held")
        return healthy_start(wait)

    rig.manager.start = start
    rig.app._heal_webapp(3)
    assert rig.alerts == [] and heal_incidents.load()[0].outcome == heal_incidents.PENDING
    rig.table.now = 60.0
    rig.app._heal_webapp(4)
    assert len(rig.manager.pids) == 1  # hands off while the forced one boots
    rig.app._on_webapp_recover()

    (incident,) = heal_incidents.load()
    assert incident.outcome == heal_incidents.CAME_BACK and "socket is held" in incident.error
    assert incident.trigger == "self-heal restart failed"
    assert len(rig.alerts) == 1 and "answering again" in rig.alerts[0][1]


def test_a_forced_restart_that_raises_too_alerts_once(monkeypatch, tmp_path):
    rig = _Rig(monkeypatch, tmp_path, HEALTH_DOWN)

    def start(wait: bool = True):
        raise RuntimeError("no interpreter")

    rig.manager.start = start
    rig.probe_until(120)
    assert rig.log.count("outcome=restart-failed") == 1
    assert [a for a in rig.alerts if "forced restart failed too" in a[1]] == rig.alerts and len(rig.alerts) == 1


_ALIVE = {"process": {"state": "alive"}, "port": "accepted", "version": {"state": "no answer"}}
_REFUSED = {**_ALIVE, "port": "refused"}
_GONE = {"process": {"state": "exited", "exit_code": 1}, "port": "refused"}


def test_the_record_keeps_the_first_settled_cause_and_names_what_still_fails(monkeypatch, tmp_path):
    rig = _Rig(monkeypatch, tmp_path, HEALTH_BOUND_NOT_ANSWERING)
    looks = [{**_ALIVE, "stall": "slow.py:9 in read_all"}, _REFUSED, {**_REFUSED, "network": {"state": "down"}}]
    seen = iter(looks)
    rig.app.escalation._capture = lambda *_a: next(seen)
    rig.probe_until(40)

    (incident,) = heal_incidents.load()
    assert incident.evidence == dict(zip(
        ("before the restart", "before the forced restart", "after the forced restart"), looks))
    assert incident.trigger == "first restart did not help in 5 min: port refused"
    row = heal_incidents.page_row(incident)
    assert row["cause"] == "Process alive, stuck in slow.py:9 in read_all"
    assert row["still"] == "port refused, network down" and "evidence" not in row
    assert "Still failing: port refused, network down." in rig.alerts[0][1]
    rig.app._on_webapp_recover()
    assert heal_incidents.load()[0].still == ""


def test_a_webapp_the_launcher_stopped_itself_is_not_the_cause(monkeypatch, tmp_path):
    """The restart raised after the stop, so the process is gone by our own hand."""
    rig = _Rig(monkeypatch, tmp_path, HEALTH_DOWN)
    seen = iter([_ALIVE, _GONE, _GONE])
    rig.app.escalation._capture = lambda *_a: next(seen)

    def start(wait: bool = True):
        raise RuntimeError("no interpreter")

    rig.manager.start = start
    rig.app._heal_webapp(3)
    (incident,) = heal_incidents.load()
    assert incident.cause == "Cause unknown: process alive, no answer"
    assert incident.still == "webapp process exited (code 1), port refused"
    assert len(incident.evidence) == 3


def test_evidence_that_cannot_be_read_never_stops_the_restart(monkeypatch, tmp_path):
    rig = _Rig(monkeypatch, tmp_path, HEALTH_BOUND_NOT_ANSWERING)

    def _refuse(*_a):
        raise OSError("not today")

    rig.app.escalation._capture = _refuse
    rig.probe_until(40)
    (incident,) = heal_incidents.load()
    assert incident.pid_started == 102
    assert incident.cause.startswith("Cause unknown") and incident.still == "unknown"


def test_the_tray_reads_its_own_webapp_and_blanks_its_secrets(monkeypatch, tmp_path):
    monkeypatch.setattr(webapp_stderr, "LOG_PATH", tmp_path / "webapp-stderr.log")
    webapp_stderr.LOG_PATH.write_text("GET /x?token=abcdef123 hush-hush\n", encoding="utf-8")
    monkeypatch.setattr(network_check, "check", lambda _name: {"state": "up"})
    monkeypatch.setattr(failure_evidence, "CONNECT_TIMEOUT_S", 0.3)
    with socket.create_server(("127.0.0.1", 0)) as probe:
        port = probe.getsockname()[1]
    monkeypatch.setattr(tray, "load_webapp_config", lambda: SimpleNamespace(
        auth_token="hush-hush", session_host_port=port))
    app = tray.TrayApp.__new__(tray.TrayApp)
    app.manager = WebappManager(WebappManagerConfig(remote_access=False, port=port))
    seen = app._capture_evidence(datetime.now(), 0.0)
    assert seen["log"] == ["GET /x?token=[redacted] [redacted]"]
    assert seen["port"] in ("refused", "no answer") and seen["process"]["state"] == "unknown"


def test_the_hourly_cap_also_holds_the_forced_restart(monkeypatch, tmp_path):
    rig = _Rig(monkeypatch, tmp_path, HEALTH_DOWN)
    for _ in range(3):
        rig.app.webapp_healer._budget.record()
    rig.app.escalation.heal_ran(RuntimeError("boom"))
    rig.app._heal_webapp(3)
    rig.app._heal_webapp(4)
    assert rig.manager.pids == [] and rig.log.count("FORCE-RESTART webapp deferred") == 1


def test_the_forced_restart_stops_a_child_still_in_its_startup_window(monkeypatch, tmp_path):
    rig = _Rig(monkeypatch, tmp_path, HEALTH_DOWN)
    rig.app._spawn_webapp()
    rig.app.respawn_guard.track(101)
    assert rig.app._force_restart_webapp() == (101, 102)
    assert rig.table.stopped == [101]

    monkeypatch.setattr(tray, "stop_process_tree", lambda _pid: None)
    monkeypatch.setattr(tray, "STOPPED_WAIT_S", 0.0)
    with pytest.raises(RuntimeError, match="pid 102 survived its stop"):
        rig.app._force_restart_webapp()
    assert len(rig.manager.pids) == 2


@pytest.mark.parametrize("age_s", [0.0, 600.0], ids=["inside the startup window", "past it"])
def test_the_forced_restart_waits_for_a_delayed_exit_and_reaps_it(monkeypatch, tmp_path, age_s):
    """POSIX: a signalled child exits later, and reads as alive until its parent polls it."""
    rig = _Rig(monkeypatch, tmp_path, HEALTH_DOWN)
    rig.app._spawn_webapp()
    rig.app.respawn_guard.track(101)
    rig.table.now = age_s
    polls: List[int] = []
    poll_child = rig.manager.child_pid

    def child_pid():
        if rig.table.stopped and 101 in rig.table.alive:
            polls.append(1)
            if len(polls) > 3:
                rig.table.alive.discard(101)
        return poll_child()

    rig.manager.child_pid = child_pid
    monkeypatch.setattr(tray, "stop_process_tree", rig.table.stopped.append)  # signalled, not yet gone
    rig.app.respawn_guard._stop_tree = rig.table.stopped.append
    assert rig.app._force_restart_webapp() == (101, 102)
    assert rig.table.stopped == [101]


_SILENT = "import socket, sys, time; s = socket.create_server(('127.0.0.1', int(sys.argv[1]))); time.sleep(60)"
_ANSWERS = """
import sys
from http.server import BaseHTTPRequestHandler, HTTPServer
class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200); self.end_headers()
HTTPServer(("127.0.0.1", int(sys.argv[1])), Handler).serve_forever()
"""


@pytest.fixture
def wedged(monkeypatch, tmp_path):
    """A tray over real processes on a real port: its webapp holds the port and never
    answers, and the next one it starts serves."""
    with socket.create_server(("127.0.0.1", 0)) as probe:
        port = probe.getsockname()[1]
    monkeypatch.setattr(manager_mod, "check_tailscale_cert", lambda: None)
    monkeypatch.setattr(webapp_stderr, "LOG_PATH", tmp_path / "webapp-stderr.log")
    monkeypatch.setattr(tray, "WATCHDOG_LOG", tmp_path / "watchdog.log")
    manager = WebappManager(WebappManagerConfig(remote_access=False, port=port, request_timeout_seconds=0.3))
    code = [_SILENT]
    monkeypatch.setattr(manager, "plan_launch", lambda: (
        [sys.executable, "-c", code[0], str(port)], {**os.environ, BIND_STATE_ENV: "local"}))
    app = tray.TrayApp.__new__(tray.TrayApp)
    app.manager, app.respawn_guard = manager, RespawnGuard(lambda _line: None)
    app.escalation = SimpleNamespace(before_restart=lambda: None)
    app.webapp_healer = SelfHealer("webapp", app._restart_webapp_for_heal, RestartBudget(), lambda _line: None)
    app._spawn_webapp()
    first = manager._proc
    try:
        _wait_for(lambda: manager.probe_health() == HEALTH_BOUND_NOT_ANSWERING)
        code[0] = _ANSWERS
        yield app
    finally:
        first.kill()
        manager.stop()


def test_a_real_silent_webapp_is_stopped_by_pid_and_its_replacement_answers(wedged):
    first = wedged.manager.child_pid()
    wedged.respawn_guard.track(first)
    stopped, started = wedged._force_restart_webapp()
    assert stopped == first and started != first and process_identity(first) is None
    _wait_for(lambda: wedged.manager.probe_health() == HEALTH_ANSWERING)


class _GoneHandle:
    """A child that ends at the first stop step while every call on its handle raises WinError 6."""

    def __init__(self, child: subprocess.Popen) -> None:
        self._child = child
        self.pid = child.pid

    def _end(self, *_a, **_kw):
        self._child.kill()
        self._child.wait(10)
        self._invalid()

    def _invalid(self, *_a, **_kw):
        raise OSError(9, "The handle is invalid", None, 6)

    send_signal = terminate = kill = _end
    poll = wait = _invalid


def test_a_stop_on_an_invalid_handle_still_starts_the_replacement(wedged):
    wedged.manager._proc = _GoneHandle(wedged.manager._proc)
    wedged.webapp_healer.attempt("wedge")
    assert wedged.webapp_healer.last_error is None
    _wait_for(lambda: wedged.manager.probe_health() == HEALTH_ANSWERING)


def test_a_stop_that_raises_still_starts_the_replacement(wedged, monkeypatch):
    first = wedged.manager._proc

    def _boom():
        raise SystemError("returned a result with an exception set")

    def _reclaim(_port):
        first.kill()
        first.wait(10)

    with monkeypatch.context() as patched:
        patched.setattr(wedged.manager, "stop", _boom)
        patched.setattr(tray, "_reclaim_port", _reclaim)
        wedged.webapp_healer.attempt("wedge")
    assert wedged.webapp_healer.last_error is None
    assert "STOP webapp raised SystemError" in tray.WATCHDOG_LOG.read_text(encoding="utf-8")
    _wait_for(lambda: wedged.manager.probe_health() == HEALTH_ANSWERING)


def _wait_for(ready) -> None:
    deadline = time.monotonic() + 20
    while not ready():
        assert time.monotonic() < deadline, "not reached within 20 s"
        time.sleep(0.05)


def test_a_saved_log_window_holds_the_forced_restart_in_time_order(monkeypatch, tmp_path):
    rig = _Rig(monkeypatch, tmp_path, HEALTH_DOWN)
    monkeypatch.setattr(log_window, "LOG_DIR", rig.log_path.parent)
    rig.app.escalation._capture = lambda *_a: {**_REFUSED, "log": ["a line secret-value"]}
    rig.app.escalation.heal_ran(RuntimeError("boom"))
    rig.app._heal_webapp(3)
    rig.app._on_webapp_recover()

    now = datetime.now()
    before, old = now - timedelta(minutes=5), now - timedelta(minutes=20)
    (rig.log_path.parent / "webapp-warnings.log").write_text(
        f"{old:%Y-%m-%d %H:%M:%S},001 [WARNING] too old\n  its traceback\n"
        f"{before:%Y-%m-%d %H:%M:%S},001 [WARNING] GET /x?token=abcdef123 secret-value\n  its traceback\n",
        encoding="utf-8",
    )
    text = log_window.build(SimpleNamespace(auth_token="secret-value"), 15, now=now + timedelta(seconds=1))
    assert "started pid 101" in text and "outcome=came-back" in text
    assert text.index("[webapp-warnings]") < text.index("[watchdog]")
    assert "too old" not in text and text.count("its traceback") == 1
    assert "Port refused: process alive, not listening" in text and "      a line [redacted]" in text
    assert "abcdef123" not in text and "secret-value" not in text


def test_only_the_last_four_incidents_are_kept_and_a_damaged_list_is_said(tmp_path):
    for n in range(7):
        heal_incidents.save(heal_incidents.Incident(f"2026-01-01T00:00:0{n}", "t", "down", 3))
    assert [i.at[-1] for i in heal_incidents.load()] == ["6", "5", "4", "3"]
    heal_incidents.STORE.write_text("{", encoding="utf-8")
    with pytest.raises(heal_incidents.UnreadableStore):
        heal_incidents.load()


_STALL = """
import asyncio, sys, threading, time
from pathlib import Path
from src.monitoring import stall_watch, webapp_stderr
webapp_stderr.LOG_PATH = Path(sys.argv[1])
def stuck_here(): time.sleep(1.2)
async def main():
    threading.Thread(target=time.sleep, args=(3,), daemon=True).start()
    watch = stall_watch.StallWatch(asyncio.get_running_loop(), 2, tick_s=0.1, stall_s=0.4)
    watch.start()
    await asyncio.sleep(0.3)
    stuck_here()
    await asyncio.sleep(0.3)
    watch.stop()
asyncio.run(main())
"""


def test_the_incident_names_the_frame_a_real_stall_dump_was_stuck_in(tmp_path, monkeypatch, project_root):
    monkeypatch.setattr(webapp_stderr, "LOG_PATH", tmp_path / "webapp-stderr.log")
    with webapp_stderr.open_for_spawn() as handle:
        subprocess.run(
            [sys.executable, "-c", _STALL, str(webapp_stderr.LOG_PATH)],
            cwd=project_root, stderr=handle, check=True, timeout=60, creationflags=NO_WINDOW,
        )
    now = datetime.now()
    assert heal_incidents.last_stall_frame(now - timedelta(minutes=5)).endswith("in stuck_here")
    webapp_stderr.open_for_spawn().close()  # the restart moves the wedged run's output aside
    assert heal_incidents.last_stall_frame(now - timedelta(minutes=5)).endswith("in stuck_here")
    assert heal_incidents.last_stall_frame(now + timedelta(minutes=5)) == ""


def test_an_alert_telegram_cannot_send_is_shown_and_logged(monkeypatch, tmp_path):
    shown: List[tuple] = []
    monkeypatch.setattr(tray, "WATCHDOG_LOG", tmp_path / "watchdog.log")
    monkeypatch.setattr(tray, "_notify", lambda *a: shown.append(a))
    monkeypatch.setattr(tray, "load_webapp_config", lambda: SimpleNamespace(telegram_bot_token="", telegram_chat_id=""))
    _REAL_ALERT("Title", "Body")
    assert shown == [("Title", "Body")]
    assert "ALERT not sent by Telegram" in (tmp_path / "watchdog.log").read_text(encoding="utf-8")


class _Webapp:
    """What a webapp start does for prevent lock: read the saved config and run its loop."""

    def __init__(self, config_path) -> None:
        self.steps: List[bool] = []
        self._armed = threading.Event()
        cfg = load_webapp_config(config_path)
        self._thread = threading.Thread(target=self._serve, args=(cfg,), daemon=True)
        self._thread.start()

    def _serve(self, cfg) -> None:
        async def serve() -> None:
            app = SimpleNamespace(state=SimpleNamespace(webapp_config=cfg))
            loop = asyncio.create_task(prevent_lock.tick_forever(app, self))
            await asyncio.to_thread(self._armed.wait, 5)
            loop.cancel()

        asyncio.run(serve())

    def step(self, enabled: bool) -> str:
        self.steps.append(enabled)
        self._armed.set()
        return "waiting"

    def shutdown(self) -> None:
        pass

    def armed(self) -> bool:
        self._armed.wait(5)
        self._thread.join(5)
        return self.steps[:1] == [True]


@pytest.mark.parametrize("forced", [False, True], ids=["self-heal", "forced"])
def test_prevent_lock_keeps_its_setting_and_runs_again_after_a_restart(monkeypatch, tmp_path, forced):
    config = tmp_path / "webapp_config.json"
    config.write_text(json.dumps({"prevent_lock": True}), encoding="utf-8")
    before = config.read_bytes()
    rig = _Rig(monkeypatch, tmp_path, HEALTH_DOWN)
    started: List[_Webapp] = []
    fake_start = rig.manager.start

    def start(wait: bool = True):
        started.append(_Webapp(config))
        return fake_start(wait)

    rig.manager.start = start
    if forced:
        rig.app.escalation.heal_ran(RuntimeError("boom"))
    rig.app._heal_webapp(3)

    assert ("FORCE-RESTART" in rig.log) is forced
    assert len(started) == 1 and started[0].armed()
    assert config.read_bytes() == before


@pytest.mark.parametrize("path", ["manual", "boot", "self-heal", "forced"])
@pytest.mark.parametrize("state", [SYNC_INSTALLED, SYNC_FAILED])
def test_every_restart_path_syncs_the_packages_before_the_webapp_starts(monkeypatch, tmp_path, path, state):
    rig = _Rig(monkeypatch, tmp_path, HEALTH_DOWN)

    def sync(requirements):
        assert requirements == tray.REQUIREMENTS
        rig.manager.calls.append("sync")
        return SyncResult(state, "example 1.0 → 2.0")

    monkeypatch.setattr(self_update, "sync_requirements", sync)
    run = {
        "manual": lambda: rig.app._start_webapp(restart=True),
        "boot": lambda: rig.app._start_webapp(restart=False),
        "self-heal": rig.app._restart_webapp_for_heal,
        "forced": rig.app._force_restart_webapp,
    }[path]
    run()
    calls = rig.manager.calls
    assert calls.index("sync") < calls.index("start")
    assert f"REQUIREMENTS {state}: example 1.0 → 2.0" in rig.log
    assert len(rig.alerts) == (1 if state == SYNC_FAILED else 0)
    rig.app._sync_requirements()
    assert len(rig.alerts) <= 1


def test_helpers_too_old_to_check_the_packages_still_start_the_webapp(monkeypatch, tmp_path):
    rig = _Rig(monkeypatch, tmp_path, HEALTH_DOWN)
    monkeypatch.delattr(self_update, "sync_requirements")
    rig.app._start_webapp(restart=True)
    assert "start" in rig.manager.calls and rig.app._preparing is False
    assert "REQUIREMENTS failed: The installed fleet-helpers is too old" in rig.log
    assert len(rig.alerts) == 1


def test_this_repos_own_requirements_can_all_be_compared():
    self_update.packages_to_install(tray.REQUIREMENTS.read_text(encoding="utf-8"))


def test_a_package_install_is_neither_a_wedge_nor_a_reason_to_restart(monkeypatch, tmp_path):
    rig = _Rig(monkeypatch, tmp_path, HEALTH_DOWN)
    rig.app._preparing = True
    rig.app._on_webapp_wedge(3)
    rig.app._heal_webapp(4)
    assert rig.manager.calls == [] and "packages install" in rig.log and "WEDGE" not in rig.log

"""The tray starts the voice connector only while it is switched on."""

from __future__ import annotations

import logging
import subprocess

import pytest

from app.tray import voice_connector as tray_vc
from src.voice_connector.standing import supervisor_status
from src.voice_connector.standing.config import parse

ON = {
    "enabled": True,
    "port": 9999,
    "vendors": {"claude": True},
    "access_team_domain": "example-team.cloudflareaccess.com",
    "access_audience": "aud",
    "owner_email": "owner@example.test",
}


class FakeChild:
    pid = 4242

    def __init__(self):
        self.terminated = False

    def poll(self):
        return None

    def terminate(self):
        self.terminated = True

    def wait(self, timeout=None):
        return 0

    def kill(self):  # pragma: no cover - only when terminate is ignored
        raise AssertionError("killed")


@pytest.fixture
def spawned(monkeypatch, tmp_path):
    monkeypatch.setattr(tray_vc, "PROCESS_LOG", tmp_path / "voice-connector-process.log")
    monkeypatch.setattr(supervisor_status, "STATUS_FILE", tmp_path / "voice-connector-status.json")
    calls = []

    def spawn(cmd, **kwargs):
        calls.append((cmd, kwargs))
        return FakeChild()

    return calls, spawn


def _process(block, spawn, listening=False):
    return tray_vc.VoiceConnectorProcess(
        load=lambda: parse(block), spawn=spawn, port_listening=lambda port: listening
    )


def test_off_spawns_nothing_and_says_so(spawned, caplog):
    calls, spawn = spawned
    with caplog.at_level(logging.INFO):
        outcome = _process({}, spawn).start()
    assert calls == []
    assert "voice connector off" in outcome
    assert "voice connector off" in caplog.text


def test_incomplete_config_spawns_nothing(spawned):
    calls, spawn = spawned
    outcome = _process({"enabled": True}, spawn).start()
    assert calls == [] and "not started" in outcome


def test_port_in_use_spawns_nothing(spawned):
    calls, spawn = spawned
    outcome = _process(ON, spawn, listening=True).start()
    assert calls == [] and "already in use" in outcome


def test_on_spawns_a_windowless_child_and_stops_it(spawned):
    calls, spawn = spawned
    process = _process(ON, spawn)
    assert "started on :9999" in process.start()
    (cmd, kwargs), = calls
    assert cmd[-1] == "voice-connector"
    assert kwargs["creationflags"] == tray_vc.NO_WINDOW
    assert kwargs["stderr"] is subprocess.STDOUT
    child = process._child
    process.stop()
    assert child.terminated
    process.stop()  # a second stop is a no-op


def _switchable(block, spawn):
    box = {"block": dict(block)}
    process = tray_vc.VoiceConnectorProcess(
        load=lambda: parse(box["block"]), spawn=spawn, port_listening=lambda port: False
    )
    return box, process


def test_tick_follows_the_switches(spawned):
    calls, spawn = spawned
    box, process = _switchable(ON, spawn)
    assert "started" in process.tick()
    assert process.tick() is None  # unchanged config: nothing to do
    first = process._child

    box["block"] = {**ON, "vendors": {"claude": True, "grok": True}}
    assert "started" in process.tick()  # a vendor switch restarts it
    assert first.terminated and len(calls) == 2

    box["block"] = {**ON, "enabled": False}
    assert "voice connector off" in process.tick()
    assert process._child is None and len(calls) == 2


def test_follow_starts_at_once_and_ends_with_its_event(spawned):
    import threading

    calls, spawn = spawned
    seen = []
    process = tray_vc.VoiceConnectorProcess(
        load=lambda: parse(ON), spawn=spawn, port_listening=lambda port: False, notify=seen.append
    )
    stop = threading.Event()
    stop.set()
    process.follow(stop, interval_s=0.01)
    assert len(calls) == 1 and "started" in seen[0]


def _free_port() -> int:
    import socket

    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _connects(port: int) -> bool:
    import socket

    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.5):
            return True
    except OSError:
        return False


def test_master_switch_off_stops_a_real_listener_within_five_seconds(monkeypatch, tmp_path):
    """A real child listening on loopback: after the switch turns off, one
    follow beat stops it and a connection is then refused."""
    import sys
    import time

    monkeypatch.setattr(tray_vc, "PROCESS_LOG", tmp_path / "voice-connector-process.log")
    monkeypatch.setattr(supervisor_status, "STATUS_FILE", tmp_path / "voice-connector-status.json")
    port = _free_port()

    def spawn(cmd, **kwargs):
        return subprocess.Popen(
            [sys.executable, "-m", "http.server", str(port), "--bind", "127.0.0.1"], **kwargs
        )

    box, process = _switchable({**ON, "port": port}, spawn)
    try:
        assert "started" in process.tick()
        deadline = time.monotonic() + 10
        while not _connects(port):
            assert time.monotonic() < deadline, "the stand-in listener never came up"
            time.sleep(0.1)

        box["block"] = {**ON, "port": port, "enabled": False}
        switched_at = time.monotonic()
        time.sleep(tray_vc.FOLLOW_INTERVAL_S)  # the beat the tray's loop waits
        process.tick()
        while _connects(port):
            assert time.monotonic() - switched_at < 5, "still listening 5 s after the switch"
            time.sleep(0.1)
        assert time.monotonic() - switched_at < 5
    finally:
        process.stop()


def test_a_restart_that_loses_the_port_race_starts_once_the_port_frees(spawned):
    """A switch change stops the child and starts again while the dying child
    still holds the port: the refused start is retried once the port frees."""
    calls, spawn = spawned
    box = {"block": dict(ON)}
    port = {"busy": False}
    process = tray_vc.VoiceConnectorProcess(
        load=lambda: parse(box["block"]), spawn=spawn, port_listening=lambda p: port["busy"]
    )
    assert "started" in process.tick()

    box["block"] = {**ON, "notify": {"message": True}}
    port["busy"] = True  # the stopped child has not let go of the port yet
    assert "already in use" in process.tick()
    assert len(calls) == 1
    assert process.tick() is None  # still held: quiet, nothing spawned

    port["busy"] = False
    assert "started" in process.tick()
    assert len(calls) == 2 and process.running()

    assert supervisor_status.read()["state"] == supervisor_status.RUNNING


def test_a_refused_start_is_recorded_for_settings(spawned):
    calls, spawn = spawned
    process = _process(ON, spawn, listening=True)
    process.tick()
    status = supervisor_status.read()
    assert status["state"] == supervisor_status.WAITING_FOR_PORT
    assert "already in use" in status["detail"] and calls == []


def test_a_crash_is_reported_once_and_left_down(spawned):
    calls, spawn = spawned
    seen = []
    process = tray_vc.VoiceConnectorProcess(
        load=lambda: parse(ON), spawn=spawn, port_listening=lambda p: False, notify=seen.append
    )
    process.tick()
    process._child.poll = lambda: 1  # it exited on its own; the port is free
    assert "exited on its own" in process.tick()
    assert process.tick() is None and process.tick() is None
    assert len(calls) == 1
    assert supervisor_status.read()["state"] == supervisor_status.EXITED
    assert sum("exited on its own" in line for line in seen) == 1


def test_every_start_refusal_and_stop_reaches_notify_with_its_cause(spawned):
    calls, spawn = spawned
    box = {"block": dict(ON)}
    port = {"busy": False}
    seen = []
    process = tray_vc.VoiceConnectorProcess(
        load=lambda: parse(box["block"]), spawn=spawn, port_listening=lambda p: port["busy"], notify=seen.append
    )
    process.tick()
    box["block"] = {**ON, "notify": {"message": True}}
    port["busy"] = True
    process.tick()
    port["busy"] = False
    process.tick()
    process.stop()
    assert [line.split(" (")[0] if "(" in line else line for line in seen] == [
        "voice connector started on :9999",
        "voice connector stopping",
        "voice connector not started",
        "voice connector started on :9999",
        "voice connector stopping",
    ]
    assert "tray start" in seen[0]
    assert "switches changed" in seen[1] and "switches changed" in seen[2]
    assert "came free after a refused start" in seen[3]
    assert "tray quit" in seen[4]


def test_a_tray_restart_overlapping_a_switch_change_ends_with_one_connector(spawned):
    """The fresh tray boots while its predecessor's connector still holds the
    port, and a switch changes before the port frees: exactly one start."""
    calls, spawn = spawned
    box = {"block": dict(ON)}
    port = {"busy": True}
    process = tray_vc.VoiceConnectorProcess(
        load=lambda: parse(box["block"]), spawn=spawn, port_listening=lambda p: port["busy"]
    )
    assert "already in use" in process.tick()  # tray start
    box["block"] = {**ON, "notify": {"turn_ended": True}}
    assert "already in use" in process.tick()  # switches changed
    port["busy"] = False
    assert "came free" in process.tick()
    for _ in range(3):
        assert process.tick() is None
    assert len(calls) == 1 and process.running()

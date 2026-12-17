"""The tray starts the voice connector only while it is switched on."""

from __future__ import annotations

import logging
import subprocess

import pytest

from app.tray import voice_connector as tray_vc
from src.voice_connector.config import parse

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


def test_a_crashed_connector_is_not_respawned_in_a_loop(spawned):
    calls, spawn = spawned
    box, process = _switchable(ON, spawn)
    process.tick()
    process._child.poll = lambda: 1  # it exited on its own
    assert process.tick() is None and len(calls) == 1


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

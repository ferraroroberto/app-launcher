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

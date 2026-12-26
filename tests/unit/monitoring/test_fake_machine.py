"""The disposable instances read invented ports and load, never this machine's."""

from __future__ import annotations

import pytest

from src import fake_machine, system_load
from src.ports import listeners


def test_listener_scan_is_invented_when_switched_on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(fake_machine.FAKE_MACHINE_ENV, "1")
    monkeypatch.setattr(listeners.diagnostics, "list_app_listeners", lambda: pytest.fail("real scan"))
    scanned = listeners._scan_listeners()
    assert [o.port for o in scanned] == [8601, 8602, 8603]


def test_load_and_address_are_fixed_when_switched_on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(fake_machine.FAKE_MACHINE_ENV, "1")
    first, second = system_load.read(), system_load.read()
    assert first == second
    assert first["level"] == "normal" and first["cpu_percent"] == 12.0
    assert system_load.trend_level() == system_load.LEVEL_NORMAL
    assert system_load.private_ip() == fake_machine.PRIVATE_IP


def test_real_readings_when_switched_off(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(fake_machine.FAKE_MACHINE_ENV, raising=False)
    system_load.reset()
    assert system_load.read()["reason"] == "warming"

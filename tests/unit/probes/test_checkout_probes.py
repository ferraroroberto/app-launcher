"""Which checkout serves a port, and the restart check, on each platform's probe answers."""

from __future__ import annotations

from pathlib import Path

import pytest

from src import diagnostics
from src.launching import process_checkout, restart_check

from ._platforms import LINUX, MACOS, PLATFORM_IDS, WINDOWS, Machine, Proc

_PORT = 8445


@pytest.fixture
def checkout(tmp_path: Path, monkeypatch) -> Path:
    root = tmp_path / "checkout"
    root.mkdir()
    monkeypatch.setattr(restart_check, "_REPO_ROOT", root)
    monkeypatch.setattr(restart_check, "RESTART_LOG", tmp_path / "restart.log")
    return root


@pytest.fixture
def on(monkeypatch):
    def install(platform, *procs):
        machine = Machine(platform, *procs)
        monkeypatch.setattr(diagnostics, "psutil", machine)
        monkeypatch.setattr(diagnostics, "scan_listeners", machine.scan_listeners, raising=False)
        monkeypatch.setattr(process_checkout, "psutil", machine)

    return install


def _server(platform, cwd: Path, **extra) -> Proc:
    return Proc(
        10, name_=platform.python_name, exe_=platform.python_exe, cwd_=str(cwd),
        listens=[("0.0.0.0", _PORT)], **extra,
    )


@pytest.mark.parametrize("platform", (WINDOWS, MACOS, LINUX), ids=PLATFORM_IDS)
def test_this_checkouts_server_is_ours_beside_another_address(on, checkout, platform):
    proxy = Proc(20, name_="tailscaled", cwd_=str(checkout.parent), listens=[("100.64.0.5", _PORT)])
    on(platform, _server(platform, checkout), proxy)
    found = process_checkout.port_owner(_PORT, checkout)
    assert (found.state, found.pids) == (process_checkout.OURS, [10])
    assert restart_check.owner(_PORT) == 0


@pytest.mark.parametrize("platform", (WINDOWS, MACOS, LINUX), ids=PLATFORM_IDS)
def test_another_checkouts_server_refuses_the_restart(on, checkout, platform):
    other = checkout.parent / "second-clone"
    other.mkdir()
    on(platform, _server(platform, other))
    assert process_checkout.port_owner(_PORT, checkout).state == process_checkout.FOREIGN
    assert restart_check.preflight(_PORT) == 1
    assert restart_check.owner(_PORT) == 1


@pytest.mark.parametrize("platform", (WINDOWS, MACOS, LINUX), ids=PLATFORM_IDS)
def test_a_refused_directory_is_unknown_never_ours(on, checkout, platform):
    on(platform, _server(platform, checkout, denied=frozenset({"cwd"})))
    assert process_checkout.process_checkout(10) is None
    assert process_checkout.port_owner(_PORT, checkout).state == process_checkout.UNKNOWN
    assert restart_check.preflight(_PORT) == 0  # not confirmed, the check after decides
    assert restart_check.owner(_PORT) == 1
    ok, reason = restart_check.decide(
        {"pid": 1}, {"pid": 10, "git_sha": "abc1234"}, "abc1234", root=checkout
    )
    assert ok is False and "cannot confirm" in reason


@pytest.mark.parametrize("platform", (MACOS, LINUX), ids=("darwin", "linux"))
def test_a_port_held_by_a_hidden_owner_is_not_a_free_port(on, checkout, platform):
    on(platform, Proc(1, listens=[("0.0.0.0", _PORT)], owner_hidden=True))
    found = process_checkout.port_owner(_PORT, checkout)
    assert found.listening is True and found.state == process_checkout.UNKNOWN
    assert "could not be read" in found.detail

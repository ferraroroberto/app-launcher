"""``src.diagnostics`` against each platform's socket table and process refusals."""

from __future__ import annotations

from dataclasses import replace

import pytest

from src import diagnostics

from ._platforms import LINUX, MACOS, PLATFORM_IDS, PLATFORMS, WINDOWS, Machine, Proc

_PORT = 8445
_PROBE_ADDRESSES = frozenset({"0.0.0.0", "::", "127.0.0.1", "::1"})


@pytest.fixture
def on(monkeypatch):
    def install(platform, *procs):
        machine = Machine(platform, *procs)
        monkeypatch.setattr(diagnostics, "psutil", machine)
        return machine

    return install


@pytest.mark.parametrize("platform", PLATFORMS, ids=PLATFORM_IDS)
def test_a_listener_on_another_address_is_not_counted(on, platform):
    # macOS and Linux let a tailnet proxy hold the same port on its own address.
    on(
        platform,
        Proc(10, listens=[("0.0.0.0", _PORT), ("::", _PORT)]),
        Proc(20, listens=[("100.64.0.5", _PORT)]),
    )
    assert diagnostics.listener_pids(_PORT, _PROBE_ADDRESSES) == [10]
    assert diagnostics.listener_pids(_PORT) == [10, 20]


def test_a_refused_macos_scan_falls_back_to_the_processes_it_may_read(on):
    others = Proc(1, denied=frozenset({"net_connections"}))
    on(MACOS, others, Proc(10, listens=[("127.0.0.1", _PORT)]))
    assert diagnostics.listener_pids(_PORT) == [10]
    # Nothing readable listens, and the unreadable process could: unknown, not empty.
    assert diagnostics.listener_pids(9999) is None


@pytest.mark.parametrize("platform", (WINDOWS, LINUX), ids=("win32", "linux"))
def test_a_readable_scan_with_no_listener_is_empty(on, platform):
    on(platform, Proc(10, listens=[("127.0.0.1", _PORT)]))
    assert diagnostics.listener_pids(9999) == []


@pytest.mark.parametrize("platform", PLATFORMS, ids=PLATFORM_IDS)
def test_the_port_of_a_tree_comes_from_the_child_that_answers(on, platform):
    on(
        platform,
        Proc(10, denied=frozenset({"net_connections"})),
        Proc(11, ppid_=10, listens=[("127.0.0.1", 8501)]),
    )
    assert diagnostics.listening_port_for_pid_tree(10) == 8501


@pytest.mark.parametrize("platform", (WINDOWS, LINUX), ids=("win32", "linux"))
def test_the_interpreter_name_marks_an_app_listener(on, monkeypatch, platform):
    on(
        platform,
        Proc(10, name_=platform.python_name, exe_=platform.python_exe, listens=[("0.0.0.0", 8501)]),
        Proc(20, name_="postgres", listens=[("0.0.0.0", 5432)]),
    )
    monkeypatch.setattr(diagnostics, "_psutil_ppid", lambda pid: None)
    assert [(o.port, o.name) for o in diagnostics.list_app_listeners()] == [(8501, platform.python_name)]


def test_the_macos_framework_name_marks_an_app_listener_on_a_root_scan(on, monkeypatch):
    # Run as root, macOS answers the whole table and names the framework binary "Python".
    root_macos = replace(MACOS, scan_allowed=True)
    on(root_macos, Proc(10, name_=MACOS.python_name, exe_=MACOS.python_exe, listens=[("0.0.0.0", 8501)]))
    monkeypatch.setattr(diagnostics, "_psutil_ppid", lambda pid: None)
    assert [o.port for o in diagnostics.list_app_listeners()] == [8501]


@pytest.mark.parametrize("platform", PLATFORMS, ids=PLATFORM_IDS)
def test_a_pid_whose_create_time_is_refused_is_still_alive(on, platform):
    on(platform, Proc(10, denied=frozenset({"create_time"})), Proc(11, create_time_=500.0))
    assert diagnostics.is_pid_alive(10, create_time_hint=1.0) is True
    assert diagnostics.is_pid_alive(11, create_time_hint=500.4) is True
    assert diagnostics.is_pid_alive(11, create_time_hint=900.0) is False  # pid reused
    assert diagnostics.is_pid_alive(999) is False

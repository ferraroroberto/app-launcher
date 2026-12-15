"""``src.diagnostics`` against each platform's socket table and process refusals."""

from __future__ import annotations

import subprocess

import pytest

from src import diagnostics
from src.ports_scan import Reason, ScanUnknown, scan_listeners

from ._platforms import LINUX, MACOS, PLATFORM_IDS, PLATFORMS, Machine, Proc

_PORT = 8445
_PROBE_ADDRESSES = frozenset({"0.0.0.0", "::", "127.0.0.1", "::1"})


@pytest.fixture
def on(monkeypatch):
    def install(platform, *procs):
        machine = Machine(platform, *procs)
        monkeypatch.setattr(diagnostics, "psutil", machine)
        monkeypatch.setattr(diagnostics, "scan_listeners", machine.scan_listeners, raising=False)
        monkeypatch.setattr(diagnostics, "_ppid_lookup", lambda: lambda pid: None)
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


@pytest.mark.parametrize("platform", (MACOS, LINUX), ids=("darwin", "linux"))
def test_a_listener_with_a_hidden_owner_is_unknown_never_nobody(on, platform):
    on(
        platform,
        Proc(1, listens=[("0.0.0.0", _PORT)], owner_hidden=True),
        Proc(10, listens=[("127.0.0.1", 8501)]),
    )
    assert diagnostics.listener_pids(_PORT) is None
    assert diagnostics.listener_addresses(_PORT) is None
    assert diagnostics.listener_pids(8501) == [10]  # another user's port hides only itself


@pytest.mark.parametrize("platform", PLATFORMS, ids=PLATFORM_IDS)
def test_a_port_is_bound_wherever_any_process_listens_on_it(on, platform):
    on(platform, Proc(10, listens=[("127.0.0.1", _PORT)]), Proc(11, listens=[("192.0.2.10", _PORT)]))
    assert diagnostics.listener_addresses(_PORT) == ("127.0.0.1", "192.0.2.10")


@pytest.mark.parametrize("platform", PLATFORMS, ids=PLATFORM_IDS)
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


@pytest.mark.parametrize("platform", PLATFORMS, ids=PLATFORM_IDS)
def test_the_interpreter_name_marks_an_app_listener(on, platform):
    on(
        platform,
        Proc(10, name_=platform.python_name, exe_=platform.python_exe, listens=[("0.0.0.0", 8501)]),
        Proc(20, name_="postgres", listens=[("0.0.0.0", 5432)]),
    )
    assert [(o.port, o.name) for o in diagnostics.list_app_listeners()] == [(8501, platform.python_name)]


@pytest.mark.parametrize("platform", (MACOS, LINUX), ids=("darwin", "linux"))
def test_an_app_list_with_a_hidden_owner_is_unknown_never_empty(on, platform):
    on(platform, Proc(1, listens=[("0.0.0.0", 22)], owner_hidden=True))
    found = diagnostics.list_app_listeners()
    assert isinstance(found, ScanUnknown) and found.reason is Reason.PARTIAL


@pytest.mark.parametrize("platform", PLATFORMS, ids=PLATFORM_IDS)
def test_a_refused_scan_is_unknown_for_a_port_and_for_the_app_list(on, monkeypatch, platform):
    on(platform)

    def refused(argv, timeout):
        raise PermissionError("operation not permitted")

    monkeypatch.setattr(
        diagnostics,
        "scan_listeners",
        lambda port=None: scan_listeners(port, runner=refused, platform=platform.sys_platform),
        raising=False,
    )
    assert diagnostics.listener_pids(_PORT) is None
    found = diagnostics.list_app_listeners()
    assert isinstance(found, ScanUnknown) and found.reason is Reason.REFUSED


@pytest.mark.parametrize("platform", PLATFORMS, ids=PLATFORM_IDS)
def test_a_scan_with_no_listing_tells_a_failing_test_what_it_got(scan_reason, platform):
    def silent(argv, timeout):
        return subprocess.CompletedProcess(list(argv), 0, "", "stand-in warning\n")

    found = scan_listeners(port=_PORT, runner=silent, platform=platform.sys_platform)
    assert isinstance(found, ScanUnknown) and found.reason is Reason.UNPARSEABLE
    assert "no socket listing (exit 0, 0 line(s), stderr: stand-in warning)" in scan_reason()


@pytest.mark.parametrize("platform", PLATFORMS, ids=PLATFORM_IDS)
def test_a_pid_whose_create_time_is_refused_is_still_alive(on, platform):
    on(platform, Proc(10, denied=frozenset({"create_time"})), Proc(11, create_time_=500.0))
    assert diagnostics.is_pid_alive(10, create_time_hint=1.0) is True
    assert diagnostics.is_pid_alive(11, create_time_hint=500.4) is True
    assert diagnostics.is_pid_alive(11, create_time_hint=900.0) is False  # pid reused
    assert diagnostics.is_pid_alive(999) is False

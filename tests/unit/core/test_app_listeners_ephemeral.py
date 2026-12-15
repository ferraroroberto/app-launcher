"""``list_app_listeners`` hides pywinpty's loopback ephemerals.

Every ``PtyProcess.spawn()`` opens a 127.0.0.1 listener on a random port in
the IANA dynamic range (49152 and up) that lingers after the PTY ends, so the
Running-apps panel listed the session host several times under bogus ports.
The filter drops loopback listeners in that range and keeps everything else.
The scan and the process table are faked, so no real PTY or socket is needed; the route on top of
this (``GET /api/ports/probe``) is pinned in ``test_ports_probe_url.py``.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from src import diagnostics
from src.ports_scan import Listener


class _Proc:
    def __init__(self, pid: int) -> None:
        self.pid = pid

    def name(self) -> str:
        return "python.exe"

    def exe(self) -> str:
        return "python.exe"

    def cwd(self) -> str:
        return f"C:/stub/{self.pid}"

    def cmdline(self) -> list:
        return ["python"]

    def ppid(self) -> int:
        return 1


@pytest.fixture
def fake_scan(monkeypatch):
    def install(listeners):
        monkeypatch.setattr(diagnostics, "scan_listeners", lambda port=None: listeners, raising=False)
        fake = SimpleNamespace(AccessDenied=PermissionError, NoSuchProcess=LookupError, Process=_Proc)
        monkeypatch.setattr(diagnostics, "psutil", fake)
        monkeypatch.setattr(diagnostics, "_ppid_lookup", lambda: lambda pid: None)

    return install


def test_loopback_ephemerals_are_hidden_and_real_listeners_kept(fake_scan) -> None:
    fake_scan([
        Listener("127.0.0.1", 8501, 10),     # a real app on loopback
        Listener("127.0.0.1", 49152, 11),    # the range's first port: pywinpty's
        Listener("127.0.0.1", 61234, 12),    # pywinpty's, deep in the range
        Listener("[::1]", 50000, 13),        # IPv6 loopback as netstat prints it, same range
        Listener("0.0.0.0", 50001, 14),      # a high port bound on every interface
        Listener("127.0.0.1", 49151, 15),    # just below the range
    ])
    ports = [owner.port for owner in diagnostics.list_app_listeners()]
    assert ports == [8501, 49151, 50001]


def test_one_scan_takes_one_process_table_snapshot_for_every_ancestry_hop(monkeypatch) -> None:
    """psutil's per-process ``ppid()`` snapshots the whole process table on
    Windows, so the ancestry walk reads parents from one snapshot per scan."""
    snapshots = []

    class _NoPerProcessPpid(_Proc):
        def ppid(self) -> int:
            raise AssertionError("a per-process ppid() is a whole-table snapshot")

    def ppid_map() -> dict:
        snapshots.append(1)
        # 30 -> 20 -> 10 -> 1: two hops to the parent listener, three to the top.
        return {30: 25, 25: 20, 20: 15, 15: 10, 10: 1, 11: 1}

    monkeypatch.setattr(diagnostics, "scan_listeners", lambda port=None: [
        Listener("0.0.0.0", 8000, 10), Listener("0.0.0.0", 8001, 20),
        Listener("0.0.0.0", 8002, 30), Listener("0.0.0.0", 8003, 11),
    ], raising=False)
    monkeypatch.setattr(diagnostics, "psutil", SimpleNamespace(
        AccessDenied=PermissionError, NoSuchProcess=LookupError, Error=Exception,
        Process=_NoPerProcessPpid, _ppid_map=ppid_map,
    ))

    owners = {o.port: o for o in diagnostics.list_app_listeners()}

    assert len(snapshots) == 1
    assert owners[8001].parent_pid == 10 and owners[8002].parent_pid == 20
    assert owners[8000].parent_pid is None

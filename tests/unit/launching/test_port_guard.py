"""``scripts/webapp.bat`` must not start a second server on a port something already listens on.

Windows lets a second process bind a port that is in use when it binds with address reuse, as
hypercorn does, so without the guard two launchers listen on one port and requests reach either.
The listeners here are real processes bound the way the server binds.
"""

from __future__ import annotations

import os
import socket
import subprocess
import sys
from pathlib import Path
from typing import Iterator

import pytest

from src.launching import port_guard
from src.launching.process_checkout import UNKNOWN, PortOwner
from src.subprocess_flags import NO_WINDOW

REPO_ROOT = Path(__file__).resolve().parents[3]
TIMEOUT_S = 60

_LISTENER = """
import os, socket, sys, time
s = socket.socket()
s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
s.bind(("0.0.0.0", int(sys.argv[1])))
s.listen(1)
print(os.getpid(), flush=True)
time.sleep(60)
"""


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


@pytest.fixture
def listener(tmp_path: Path) -> Iterator:
    """``listener()`` starts a process listening on a throwaway port; returns ``(port, pid)``."""
    procs: list["subprocess.Popen[str]"] = []

    def _start() -> tuple[int, int]:
        port = _free_port()
        script = tmp_path / "listener.py"
        script.write_text(_LISTENER, encoding="utf-8")
        proc = subprocess.Popen(
            [sys.executable, str(script), str(port)], stdout=subprocess.PIPE, text=True, creationflags=NO_WINDOW,
        )
        procs.append(proc)
        assert proc.stdout is not None
        return port, int(proc.stdout.readline())

    yield _start
    for proc in procs:
        proc.kill()
        proc.wait(timeout=10)


def _guard(port: int) -> "subprocess.CompletedProcess[str]":
    # Both ends pinned: the child's message starts with an emoji, and the caller's shell may set PYTHONIOENCODING.
    return subprocess.run(
        [sys.executable, "-m", "src.launching.port_guard", "--port", str(port)],
        cwd=str(REPO_ROOT), capture_output=True, encoding="utf-8", env={**os.environ, "PYTHONIOENCODING": "utf-8"},
        timeout=TIMEOUT_S, creationflags=NO_WINDOW,
    )


def test_a_busy_port_exits_non_zero_and_names_the_port_and_the_holder(listener) -> None:
    port, pid = listener()
    result = _guard(port)
    assert result.returncode == 1
    assert f"port {port} is already in use by pid {pid}" in result.stderr


def test_a_free_port_exits_zero() -> None:
    result = _guard(_free_port())
    assert result.returncode == 0, result.stderr
    assert "is free" in result.stderr


def test_an_unreadable_holder_that_accepts_connections_still_refuses(listener, monkeypatch) -> None:
    port, _ = listener()
    monkeypatch.setattr(port_guard, "port_owner", lambda *_a, **_k: PortOwner(UNKNOWN, [], None, "scan failed"))
    code, message = port_guard.check_port_free(port)
    assert code == 1
    assert "could not be read" in message


def test_an_unconfirmed_scan_with_nothing_answering_is_reported_as_not_confirmed(monkeypatch) -> None:
    monkeypatch.setattr(port_guard, "port_owner", lambda *_a, **_k: PortOwner(UNKNOWN, [], None, "scan failed"))
    code, message = port_guard.check_port_free(_free_port())
    assert code == 0
    assert "NOT CONFIRMED" in message
    assert "is free" not in message


def test_webapp_bat_runs_the_guard_before_it_starts_the_server() -> None:
    lines = (REPO_ROOT / "scripts" / "webapp.bat").read_text(encoding="utf-8").splitlines()
    code = [line for line in lines if not line.lstrip().upper().startswith("REM")]
    guard = next(i for i, line in enumerate(code) if "-m src.launching.port_guard --port %PORT%" in line)
    assert code[guard + 1].strip() == "if errorlevel 1 exit /b 1"
    assert all(i > guard for i, line in enumerate(code) if "-m app.webapp.serve" in line)

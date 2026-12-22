"""The webapp's own output: what lands in the log, that it stays capped, and the stall dump."""

from __future__ import annotations

import os
import socket
import subprocess
import sys
from pathlib import Path
from typing import List

import pytest

from app.webapp import manager as manager_mod
from app.webapp.bind import BIND_STATE_ENV
from app.webapp.manager import WebappManager, WebappManagerConfig
from src.monitoring import webapp_stderr
from src.subprocess_flags import NO_WINDOW

ROOT = Path(__file__).resolve().parents[3]
CAP = 2_000

# Runs in a child whose stderr is the log, as the tray spawns the webapp.
_PRELUDE = """
import asyncio, ctypes, sys, time
from pathlib import Path
from src.monitoring import stall_watch, webapp_stderr
webapp_stderr.LOG_PATH = Path(sys.argv[1])
"""

_STALL = _PRELUDE + """
def python_block(): time.sleep(1.5)
def gil_block():
    # A PyDLL call keeps the GIL, so this is one 2 s C call on a machine of any speed.
    if sys.platform == "win32": ctypes.PyDLL("kernel32").Sleep(2000)
    else: ctypes.PyDLL(None).sleep(2)
async def main():
    assert stall_watch._log_fd() is not None
    watch = stall_watch.StallWatch(asyncio.get_running_loop(), 2, tick_s=0.1, stall_s=0.5, timer_margin_s=0.3)
    watch.start()
    await asyncio.sleep(0.5)
    globals()[sys.argv[2]]()
    await asyncio.sleep(0.5)
    watch.stop()
asyncio.run(main())
"""

_FLOOD = _PRELUDE + """
webapp_stderr.MAX_BYTES = 2000
for n in range(400):
    print(f"line {n:04d}", file=sys.stderr, flush=True)
    webapp_stderr.enforce_cap(2)
"""


@pytest.fixture
def log(tmp_path, monkeypatch) -> Path:
    path = tmp_path / "webapp" / "webapp-stderr.log"
    monkeypatch.setattr(webapp_stderr, "LOG_PATH", path)
    return path


def _run_with_log(code: str, *args: str) -> None:
    handle = webapp_stderr.open_for_spawn()
    assert handle is not None
    with handle:
        done = subprocess.run(
            [sys.executable, "-c", code, str(webapp_stderr.LOG_PATH), *args],
            cwd=ROOT, stdout=handle, stderr=subprocess.STDOUT, timeout=60,
            creationflags=NO_WINDOW, check=False,
        )
    assert done.returncode == 0, webapp_stderr.LOG_PATH.read_text(encoding="utf-8")


def _spawn_crashing(monkeypatch, text: str) -> None:
    monkeypatch.setattr(manager_mod, "check_tailscale_cert", lambda: None)
    with socket.create_server(("127.0.0.1", 0)) as probe:
        port = probe.getsockname()[1]
    manager = WebappManager(WebappManagerConfig(remote_access=False, port=port, request_timeout_seconds=0.1))
    command: List[str] = [sys.executable, "-c", f"raise RuntimeError({text!r})"]
    monkeypatch.setattr(manager, "plan_launch", lambda: (command, {**os.environ, BIND_STATE_ENV: "local"}))
    with pytest.raises(RuntimeError, match="exited before becoming ready"):
        manager.start()


def test_a_webapp_that_raises_at_startup_leaves_its_traceback_in_a_capped_log(log, monkeypatch):
    monkeypatch.setattr(webapp_stderr, "MAX_BYTES", CAP)
    previous = webapp_stderr.previous_path(log)
    for n in range(3):
        _spawn_crashing(monkeypatch, f"boot {n} " + "x" * 3 * CAP)
        assert "RuntimeError: boot" in log.read_text(encoding="utf-8")
    assert previous.stat().st_size == CAP
    _spawn_crashing(monkeypatch, "last boot")
    assert "last boot" in log.read_text(encoding="utf-8")
    assert log.stat().st_size < CAP and previous.stat().st_size == CAP


def test_an_unwritable_log_never_blocks_the_spawn(log, monkeypatch):
    log.parent.parent.joinpath("webapp").write_text("a file where the folder should be", encoding="utf-8")
    _spawn_crashing(monkeypatch, "still spawned")


def test_a_running_webapp_keeps_its_own_log_under_the_cap(log):
    _run_with_log(_FLOOD)
    text = log.read_bytes()
    assert 0 < len(text) <= CAP and b"\0" not in text
    assert b"line 0399" in text
    assert webapp_stderr.previous_path(log).stat().st_size <= CAP + 20


@pytest.mark.parametrize(
    ("block", "line"),
    [("python_block", "event loop blocked for"), ("gil_block", "no Python code ran for")],
)
def test_a_blocked_loop_leaves_one_dump_naming_the_blocking_frame(log, block, line):
    _run_with_log(_STALL, block)
    text = log.read_text(encoding="utf-8")
    assert text.count(line) == text.count("[ERROR]") == 1
    # Every dump, the thread's or the C timer's, lists the loop's thread once.
    assert text.count(f"in {block}") == 1
    assert "answering again after a stall" in text


def test_only_the_log_itself_is_ever_truncated(log, tmp_path):
    log.parent.mkdir()
    log.write_text("x", encoding="utf-8")
    with open(tmp_path / "other.txt", "wb") as other, open(log, "ab") as own:
        assert not webapp_stderr.is_log(other.fileno())
        assert webapp_stderr.is_log(own.fileno())
    assert os.path.getsize(log) == 1

"""Stop a child process this app spawned, on a handle that may already be useless.

A child can be gone, or its handle invalid, at any step of a stop. Windows then
raises (``WinError 6``, the handle is invalid) instead of saying "already exited".
Nothing here raises for that: the caller has a replacement to start, and an
exception would cancel it.
"""

from __future__ import annotations

import logging
import signal
import subprocess
import sys

import psutil

logger = logging.getLogger(__name__)

# uvicorn and hypercorn close within this once asked; past it the child is killed.
STOP_WAIT_S = 5
KILL_WAIT_S = 3


def is_alive(child: "subprocess.Popen[bytes]") -> bool:
    """Whether ``child`` still runs; its pid answers when its handle cannot."""
    try:
        return child.poll() is None
    except OSError as exc:
        alive = psutil.pid_exists(child.pid)
        logger.info(f"ℹ️ pid {child.pid}: handle unusable ({exc}); process {'still listed' if alive else 'gone'}")
        return alive


def _has_console() -> bool:
    """Whether this process has a console to send a console event through."""
    import ctypes

    return bool(ctypes.windll.kernel32.GetConsoleCP())


def _ask_to_stop(child: "subprocess.Popen[bytes]") -> None:
    """Send CTRL_BREAK, only from a process that has a console.

    A windowless tray has none: there the call always fails with WinError 6, and
    Python before 3.12.4 and 3.13.1 also leaves that error pending, so it
    surfaces from a later, unrelated call.
    """
    if sys.platform != "win32" or not _has_console():
        return
    try:
        child.send_signal(signal.CTRL_BREAK_EVENT)
    except (OSError, SystemError, ValueError) as exc:
        logger.info(f"ℹ️ pid {child.pid}: CTRL_BREAK not delivered ({type(exc).__name__}: {exc})")


def stop_child(child: "subprocess.Popen[bytes]", name: str) -> bool:
    """Ask, terminate, then kill ``child``. True when it is gone, False when that is not confirmed."""
    logger.info(f"🛑 Stopping {name} (pid={child.pid})")
    _ask_to_stop(child)
    for end, wait_s in ((child.terminate, STOP_WAIT_S), (child.kill, KILL_WAIT_S)):
        try:
            end()
            child.wait(timeout=wait_s)
            break
        except subprocess.TimeoutExpired:
            logger.info(f"ℹ️ pid {child.pid}: still running {wait_s}s after {end.__name__}")
        except (OSError, SystemError) as exc:
            logger.info(f"ℹ️ pid {child.pid}: {end.__name__} raised {type(exc).__name__}: {exc}")
            if not is_alive(child):
                break
    gone = not is_alive(child)
    if gone:
        logger.info(f"✅ {name} stopped (pid={child.pid})")
    else:
        logger.warning(f"⚠️ {name} (pid={child.pid}) not confirmed stopped")
    return gone

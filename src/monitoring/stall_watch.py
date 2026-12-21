"""Records what the webapp's event loop was blocked on, once per stall.

A blocked loop leaves the port accepting connections while nothing answers,
and the process is then killed with the evidence inside it. A daemon thread
pings the loop every :data:`TICK_S`. When a ping goes unanswered for
:data:`STALL_S`, it writes one timestamp line and every thread's stack to the
webapp's stderr log.

Python code that holds the GIL (one long regular expression, say) also stops
that thread. A C timer from :mod:`faulthandler`, re-armed with each ping,
dumps the stacks in that case, and the thread then adds only the timestamp.

A stall is timed from an unanswered ping, not from the last answer, so a PC
waking from sleep does not read as one.
"""

from __future__ import annotations

import asyncio
import faulthandler
import logging
import os
import sys
import threading
import time
from datetime import datetime
from typing import Optional

from src.monitoring import webapp_stderr

logger = logging.getLogger(__name__)

TICK_S = 5.0
# A judged value: far past any slow step on the loop, and well inside the three
# minutes of failed probes the tray waits for before it alerts or restarts.
STALL_S = 20.0
# The C timer's delay past a stall: room for the thread's own dump to come first.
_TIMER_MARGIN_S = 2 * TICK_S


class StallWatch:
    """One loop's watcher. ``fd`` receives the dumps."""

    def __init__(
        self,
        loop: asyncio.AbstractEventLoop,
        fd: int,
        *,
        tick_s: float = TICK_S,
        stall_s: float = STALL_S,
        timer_margin_s: float = _TIMER_MARGIN_S,
    ) -> None:
        self._loop = loop
        self._fd = fd
        self._tick_s = tick_s
        self._stall_s = stall_s
        self._timer_s = stall_s + timer_margin_s
        self._answered = threading.Event()
        self._answered.set()
        self._pinged_at = 0.0
        self._dumped = False
        self._timer_armed = False
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name="loop-stall-watch", daemon=True)

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._thread.join(timeout=self._tick_s)
        self._stop_timer()

    def _run(self) -> None:
        while not self._stop.wait(self._tick_s):
            try:
                self._tick()
            except RuntimeError:
                return  # the loop closed: the webapp is shutting down
            except OSError as exc:
                logger.warning(f"⚠️ event-loop stall watch: {type(exc).__name__}: {exc}")

    def _tick(self) -> None:
        if not self._answered.is_set():
            if self._timer_fired():
                self._note_starved()
            elif not self._dumped and time.monotonic() - self._pinged_at >= self._stall_s:
                self._dump()
            return
        if self._dumped:
            self._dumped = False
            logger.warning("⚠️ event loop answering again after a stall; its stacks are in %s",
                           webapp_stderr.LOG_PATH.name)
        # Asked right before re-arming: native code can starve this thread at any line.
        if self._timer_fired():
            self._note_starved()
        self._answered.clear()
        self._pinged_at = time.monotonic()
        self._timer_armed = not self._dumped
        if self._timer_armed:
            faulthandler.dump_traceback_later(self._timer_s, file=self._fd)
        self._loop.call_soon_threadsafe(self._answered.set)
        if webapp_stderr.is_log(self._fd):
            webapp_stderr.enforce_cap(self._fd)

    def _timer_fired(self) -> bool:
        return self._timer_armed and time.monotonic() - self._pinged_at >= self._timer_s

    def _note_starved(self) -> None:
        """Date the C timer's dump. A PC that slept looks the same from here, so the line says so."""
        gap_s = time.monotonic() - self._pinged_at
        self._stop_timer()
        self._dumped = True
        self._write(f"no Python code ran for {gap_s:.0f}s: native code held the interpreter "
                    "(any stacks are above), or the PC slept")

    def _dump(self) -> None:
        blocked_s = time.monotonic() - self._pinged_at
        self._stop_timer()
        self._dumped = True
        self._write(f"event loop blocked for {blocked_s:.0f}s; every thread's stack follows")
        faulthandler.dump_traceback(file=self._fd, all_threads=True)

    def _stop_timer(self) -> None:
        self._timer_armed = False
        faulthandler.cancel_dump_traceback_later()

    def _write(self, text: str) -> None:
        # Straight to the descriptor: a blocked thread may hold a logging lock.
        os.write(self._fd, f"{datetime.now():%Y-%m-%d %H:%M:%S} [ERROR] {text}\n".encode("utf-8"))


def _log_fd() -> Optional[int]:
    """The stderr descriptor when it is the webapp's log, else ``None``."""
    try:
        fd = sys.stderr.fileno()
    except (AttributeError, OSError, ValueError):
        return None
    return fd if webapp_stderr.is_log(fd) else None


async def watch_forever() -> None:
    """Watch the running loop until cancelled; idle when stderr is not the webapp's log."""
    fd = _log_fd()
    if fd is None:
        logger.info("ℹ️ event-loop stall watch off: stderr is not %s", webapp_stderr.LOG_PATH.name)
        return
    watch = StallWatch(asyncio.get_running_loop(), fd)
    watch.start()
    try:
        await asyncio.Event().wait()
    finally:
        watch.stop()

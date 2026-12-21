"""The webapp's stdout and stderr on disk: one capped file plus the previous one.

The tray runs windowless, so a webapp it spawns has nowhere of its own to print
a crash. ``webapp/webapp-stderr.log`` is that place. It takes a startup
traceback, a fatal error's stack (the tray spawns the webapp with
``-X faulthandler``) and the stall dumps of :mod:`src.monitoring.stall_watch`.

Two moments keep it bounded. Each spawn moves the last run's output to
``webapp-stderr.log.1`` and starts empty, and the running webapp does the same
to its own file once it passes the cap. Both copy and truncate instead of
renaming, because Windows refuses to rename a file another process holds open.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import IO, Optional

from src import runtime_files

logger = logging.getLogger(__name__)

LOG_PATH = Path(__file__).resolve().parent.parent.parent / "webapp" / "webapp-stderr.log"
# Months of quiet runs fit in it, and so do several full stack dumps.
MAX_BYTES = 1_000_000


def previous_path(path: Path) -> Path:
    return path.with_name(path.name + ".1")


def _keep_previous(path: Path) -> None:
    """Copy the last :data:`MAX_BYTES` of ``path`` to its ``.1``; an empty file keeps the older one."""
    with open(path, "rb") as fh:
        size = fh.seek(0, os.SEEK_END)
        if not size:
            return
        fh.seek(max(0, size - MAX_BYTES))
        runtime_files.save_bytes(previous_path(path), fh.read(MAX_BYTES))


def open_for_spawn() -> Optional[IO[bytes]]:
    """A fresh log for the webapp about to be spawned, or ``None`` when it cannot be opened."""
    try:
        runtime_files.make_dirs(LOG_PATH.parent)
        if LOG_PATH.exists():
            _keep_previous(LOG_PATH)
        return runtime_files.open_for_write(LOG_PATH, "wb")
    except OSError as exc:
        logger.warning(f"⚠️ webapp stderr log unavailable ({exc}); this webapp's output is discarded")
        return None


def is_log(fd: int) -> bool:
    """Whether ``fd`` writes to the log, so a console or a test's capture is never truncated."""
    try:
        return os.path.samestat(os.fstat(fd), os.stat(LOG_PATH))
    except OSError:
        return False


def enforce_cap(fd: int) -> bool:
    """Move the output so far to ``.1`` and empty the file behind ``fd`` once it passes the cap."""
    if os.fstat(fd).st_size <= MAX_BYTES:
        return False
    _keep_previous(LOG_PATH)
    os.ftruncate(fd, 0)
    # The write position is shared with stdout; left where it was, the next
    # line would land after a gap of zero bytes.
    os.lseek(fd, 0, os.SEEK_SET)
    return True

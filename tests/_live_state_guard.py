"""Refuse a test's write to the live fleet state a running chief reads.

The chief mailbox, plan, journal and registry sit in the hooks state folder, and
a running chief acts on them. An audit hook sees every open, rename, remove and
mkdir in the process, so it holds however a test got the live path: its own
``write_text``, the app's writer, or a config that resolved to the defaults.

``tests/conftest.py`` installs it at import. Python offers no way to remove an
audit hook, so a thread that outlives its test is covered too. A child process
is not: it has to be given temp paths.
"""

from __future__ import annotations

import os
import sys
from typing import Any, Tuple

from src import chief_session_end, webapp_config

_WRITE_FLAGS = os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND
#: Audit event -> how many of its leading arguments are paths it changes.
_CHANGES = {"os.mkdir": 1, "os.remove": 1, "os.rmdir": 1, "os.truncate": 1, "os.rename": 2}


def _real(path: str) -> str:
    # Resolved, because the state folder is reached through a junction and the
    # app's writers resolve a path before they open it.
    return os.path.normcase(os.path.realpath(path))


def _live_paths() -> Tuple[str, ...]:
    """The hooks state folder, plus anywhere this checkout's config moves a chief file."""
    cfg = webapp_config.load_webapp_config(
        webapp_config.DEFAULT_CONFIG_PATH, apply_env_override=False
    )
    moved = (cfg.chief_inbox_dir, cfg.chief_plan_file, cfg.chief_managed_file)
    paths = [str(chief_session_end.DEFAULT_STATE_DIR)] + [p for p in moved if os.path.isabs(p)]
    return tuple(_real(p) for p in paths)


def install() -> None:
    live = _live_paths()

    def hook(event: str, args: Tuple[Any, ...]) -> None:
        if event == "open":
            if not isinstance(args[2], int) or not args[2] & _WRITE_FLAGS:
                return
            targets = args[:1]
        elif event in _CHANGES:
            targets = args[: _CHANGES[event]]
        else:
            return
        for target in targets:
            if not isinstance(target, (str, bytes, os.PathLike)):
                continue  # an already-open file descriptor
            path = _real(os.fsdecode(target))
            if any(path == root or path.startswith(root + os.sep) for root in live):
                raise PermissionError(f"a test tried to write live fleet state: {path}")

    sys.addaudithook(hook)

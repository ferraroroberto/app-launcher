"""Restart an app a merged runtime move left on the old version, only when the owner asks.

The repo's requirements are installed into its ``.venv`` first and a failed install refuses the
restart; the restart is the repo's own ``tray.bat --restart``, never a process stopped from here.
This app restarts itself through its own restart sheet, not through here.
"""

from __future__ import annotations

import logging
import subprocess

from src.installer import venv_python
from src.launching.launcher import restart_tray_bat
from src.package_sync.move import INSTALL_TIMEOUT_S, Context, checkout_head, run_command
from src.package_sync.pins import pinned
from src.package_sync.repos import DEFAULT_REQUIREMENTS, PinnedRepo
from src.scanner import git_status

logger = logging.getLogger(__name__)


class RestartError(RuntimeError):
    """Why the restart was refused or is not confirmed; the message is the one the page shows."""


def install_requirements(row: PinnedRepo, ctx: Context) -> None:
    """The repo's requirements into its own ``.venv``; :class:`RestartError` when that fails."""
    python = venv_python(row.path)
    if not python.is_file():
        raise RestartError("not restarted: the repo has no .venv to install into")
    for name in dict.fromkeys((DEFAULT_REQUIREMENTS, row.settings.requirements)):
        if not (row.path / name).is_file():
            continue
        code, out = run_command([str(python), "-m", "pip", "install", "--disable-pip-version-check", "-r", name],
                         row.path, INSTALL_TIMEOUT_S, None, ctx)
        if code != 0:
            lines = [line.strip() for line in out.splitlines() if line.strip()]
            said = lines[-1] if lines else ("timed out" if code is None else f"exit {code}")
            raise RestartError(f"not restarted: installing {name} failed: {said}")


def restart(row: PinnedRepo, target: str, ctx: Context) -> None:
    """Restart ``row``'s app onto ``target``; :class:`RestartError` when it must not or did not."""
    base = row.settings.base or git_status(row.path).default_branch or "main"
    on = checkout_head(row.path)[0]
    if on != base:
        raise RestartError(f"not restarted: the checkout is on {on or 'an unreadable branch'}, not {base}")
    try:
        pin = pinned(row.package, (row.path / row.settings.requirements).read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError) as exc:
        raise RestartError(f"not restarted: its requirements could not be read ({exc})") from exc
    if pin != target:
        raise RestartError(f"not restarted: it pins {pin or 'no version'}, not {target}")
    install_requirements(row, ctx)
    try:
        code = restart_tray_bat(row.path / "tray.bat")
    except subprocess.TimeoutExpired as exc:
        raise RestartError("the restart is not confirmed: tray.bat did not finish in time") from exc
    except OSError as exc:
        raise RestartError(f"not restarted: {exc}") from exc
    if code != 0:
        raise RestartError(f"the restart is not confirmed: tray.bat --restart exited {code}")
    logger.info("🔄 package sync: %s restarted onto %s %s", row.name, row.package.name, target)

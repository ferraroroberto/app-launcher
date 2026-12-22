"""Brings this checkout's ``.venv`` in line with ``requirements.txt`` before the webapp starts.

A pull can add a package or move a pin, and a restart alone would then start
the new code on the old packages. :func:`sync` compares every line with what is
installed and hands pip only the lines that are missing or at the wrong
version. It never raises: a webapp on yesterday's packages beats no webapp, so
the caller logs the :class:`SyncResult`, alerts on a failure and starts anyway.

A linked worktree borrows the primary checkout's ``.venv`` through a junction,
so there the check is skipped: a branch's pins must not reach the live app.
"""

from __future__ import annotations

import importlib
import json
import logging
import subprocess
import sys
from dataclasses import dataclass
from importlib import metadata
from pathlib import Path
from typing import Callable, List, Optional, Tuple

from src.subprocess_flags import NO_WINDOW

logger = logging.getLogger(__name__)

PROJECT_ROOT = Path(__file__).resolve().parents[2]
REQUIREMENTS = PROJECT_ROOT / "requirements.txt"

# A judged value: room for a large wheel on a slow link. The webapp is down
# while pip runs, so a hung install must end.
INSTALL_TIMEOUT_S = 300
# Offline, pip's own defaults spend minutes on retries before it gives up.
_PIP_NETWORK_ARGS = ("--retries", "1", "--timeout", "15")
_DETAIL_LINES = 6

OK = "ok"                # everything already matches
INSTALLED = "installed"  # something did not, and pip put it right
SKIPPED = "skipped"      # not this checkout's own environment
FAILED = "failed"        # pip failed, or the check itself could not be made

Installer = Callable[[List[str]], Tuple[int, str]]


@dataclass(frozen=True)
class SyncResult:
    state: str
    detail: str


def _requirement_lines(text: str) -> List[str]:
    lines = [raw.split(" #", 1)[0].strip() for raw in text.splitlines()]
    return [line for line in lines if line and not line.startswith("#")]


def _wheel_version(url: str) -> Optional[str]:
    from packaging.utils import InvalidWheelFilename, parse_wheel_filename

    try:
        return str(parse_wheel_filename(url.split("#", 1)[0].rsplit("/", 1)[-1])[1])
    except InvalidWheelFilename:
        return None


def _url_matches(dist: metadata.Distribution, url: str) -> bool:
    """A pinned wheel matches on its version; any other URL only when pip installed from it."""
    version = _wheel_version(url)
    if version is not None:
        return dist.version == version
    return json.loads(dist.read_text("direct_url.json") or "{}").get("url") == url


def _extras_met(dist: metadata.Distribution, extras: List[str]) -> bool:
    """Whether the packages ``extras`` pull in are installed too."""
    from packaging.requirements import Requirement

    for line in dist.requires or []:
        child = Requirement(line)
        if child.marker is None or child.marker.evaluate({"extra": ""}):
            continue
        if any(child.marker.evaluate({"extra": extra}) for extra in extras):
            child.marker = None
            if not _is_met(str(child)):
                return False
    return True


def _is_met(line: str) -> bool:
    from packaging.requirements import Requirement

    req = Requirement(line)
    if req.marker is not None and not req.marker.evaluate():
        return True
    try:
        dist = metadata.distribution(req.name)
    except metadata.PackageNotFoundError:
        return False
    if req.url is not None:
        met = _url_matches(dist, req.url)
    else:
        met = req.specifier.contains(dist.version, prereleases=True)
    return met and _extras_met(dist, sorted(req.extras))


def unmet(requirements: Path) -> List[str]:
    """The lines of ``requirements`` that what is installed does not satisfy."""
    importlib.invalidate_caches()
    return [line for line in _requirement_lines(requirements.read_text(encoding="utf-8")) if not _is_met(line)]


def owns_environment(project_root: Path) -> bool:
    """Whether the running interpreter's environment really sits inside ``project_root``."""
    return Path(sys.prefix).resolve().parent == project_root.resolve()


def _python() -> str:
    """The console interpreter beside this one: the tray runs under ``pythonw``."""
    console = Path(sys.executable).with_name("python.exe")
    return str(console) if console.exists() else sys.executable


def run_pip(lines: List[str]) -> Tuple[int, str]:
    """Install ``lines``; pip's exit code and the end of what it printed."""
    done = subprocess.run(
        [_python(), "-m", "pip", "install", "--disable-pip-version-check", "--no-input",
         *_PIP_NETWORK_ARGS, *lines],
        cwd=str(PROJECT_ROOT),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=INSTALL_TIMEOUT_S,
        creationflags=NO_WINDOW,
        check=False,
    )
    return done.returncode, "\n".join((done.stdout or "").strip().splitlines()[-_DETAIL_LINES:])


def _install(requirements: Path, lines: List[str], install: Installer) -> SyncResult:
    wanted = ", ".join(lines)
    try:
        code, output = install(lines)
    except subprocess.TimeoutExpired:
        return SyncResult(FAILED, f"pip did not finish within {INSTALL_TIMEOUT_S}s installing {wanted}")
    if code != 0:
        return SyncResult(FAILED, f"pip exited {code} installing {wanted}: {output}")
    left = unmet(requirements)
    if left:
        return SyncResult(FAILED, f"pip reported success but these are still not met: {', '.join(left)}")
    return SyncResult(INSTALLED, wanted)


def sync(requirements: Path = REQUIREMENTS, install: Optional[Installer] = None) -> SyncResult:
    """Install what ``requirements`` asks for and the environment lacks. Never raises."""
    if not owns_environment(requirements.parent):
        return SyncResult(SKIPPED, "this environment belongs to another checkout")
    try:
        lines = unmet(requirements)
        return _install(requirements, lines, install or run_pip) if lines else SyncResult(OK, "")
    except Exception as exc:  # noqa: BLE001 -- an unreadable line or package record must not stop the webapp from starting
        logger.warning(f"⚠️ requirements check failed: {type(exc).__name__}: {exc}")
        return SyncResult(FAILED, f"the check itself failed ({type(exc).__name__}: {exc})")

"""Whether a runtime pin is live: the pin on the base, the release in the ``.venv``, the commit served.

A merge moves only the pin on the base. The app runs the new release once the checkout has it,
its ``.venv`` holds it and its process started after both. Each of the three is read on its own;
one that cannot be read makes the row ``unknown`` with the reason, never ``live``.

The app's port and version path come from its ``.fleet.toml`` (``[install.endpoint]``, else the
top-level ``port`` and ``/api/version``), and the request is only ever made to loopback.
"""

from __future__ import annotations

import logging
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

from src import installer_declaration as declaration
from src.git_utils import run_git
from src.package_sync import preflight
from src.package_sync.pins import pinned, version
from src.package_sync.repos import PinnedRepo
from src.ports_scan import ScanUnknown, scan_listeners
from src.restart_check import fetch_version

logger = logging.getLogger(__name__)

LIVE, BEHIND, UNKNOWN = "live", "behind", "unknown"


@dataclass(frozen=True)
class App:
    """The repo's long-running app as it is now.

    ``state``: ``served`` (it answers), ``none`` (nothing runs from the checkout) or
    ``unknown`` (with ``why``).
    """

    state: str
    port: int = 0
    version_path: str = ""
    sha: str = ""
    built_at: str = ""
    why: str = ""
    # Set when only Python processes with no port to ask make it ``unknown``: the oldest one's
    # start in epoch seconds, 0 when a start could not be read.
    since: Optional[float] = None


@dataclass(frozen=True)
class Live:
    state: str  # LIVE, BEHIND or UNKNOWN
    pin: str
    installed: str = ""  # empty: could not be read
    served: str = ""  # the commit the running app answers with; empty when none or unreadable
    running: Optional[bool] = None  # None: not established
    why: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def _site_packages(root: Path) -> List[Path]:
    venv = root / ".venv"
    return [p for p in (venv / "Lib" / "site-packages", *venv.glob("lib/python*/site-packages")) if p.is_dir()]


def installed_release(row: PinnedRepo) -> Tuple[str, float, str]:
    """``(version, installed_at, why)`` of the package in the repo's ``.venv``; version empty when unread."""
    folders = _site_packages(row.path)
    if not folders:
        return "", 0.0, "the repo has no .venv to read"
    prefix = f"{row.package.dist}-"
    try:
        found = [d for folder in folders for d in folder.glob(f"{prefix}*.dist-info")]
        if len(found) != 1:
            return "", 0.0, (f"its .venv holds no {row.package.name}" if not found
                             else f"its .venv lists {row.package.name} more than once")
        release = found[0].name[len(prefix):-len(".dist-info")]
        version(release)
        return release, found[0].stat().st_mtime, ""
    except (OSError, ValueError):
        return "", 0.0, "its installed release could not be read"


def endpoint_of(row: PinnedRepo) -> Tuple[Optional[declaration.Endpoint], int, str]:
    """``(endpoint, port, why)``; no endpoint and no why means the repo declares no port."""
    if not (row.path / ".fleet.toml").is_file():
        return None, 0, ""
    try:
        data = declaration.read_fleet_toml(row.path)
        table = (data.get("install") or {}).get("endpoint")
        top = data.get("port")
        if table is None and top is None:
            return None, 0, ""
        endpoint = declaration.parse_endpoint(table or {}, top)
        port, why = declaration.local_port(row.path, endpoint)
    except ValueError as exc:
        logger.warning("⚠️ package go-live: %s declares no readable endpoint (%s)", row.name, exc)
        return None, 0, "its .fleet.toml endpoint could not be read"
    return (endpoint, port, "") if port else (None, 0, why)


def listening_ports() -> Optional[Set[int]]:
    """Every listening TCP port, or None when the scan could not establish it."""
    found = scan_listeners()
    return None if isinstance(found, ScanUnknown) else {x.port for x in found}


def app_of(
    row: PinnedRepo,
    ports: Optional[Set[int]],
    processes: Callable[[], Optional[List[preflight.ProcessRow]]] = preflight.process_rows,
    fetch: Callable[..., Optional[Dict[str, Any]]] = fetch_version,
) -> App:
    endpoint, port, why = endpoint_of(row)
    if why:
        return App("unknown", why=why)
    if endpoint is not None:
        if ports is None:
            return App("unknown", port, why="the listening ports could not be read")
        if port in ports:
            body = fetch(port, path=endpoint.version_path)
            sha = str((body or {}).get("git_sha") or "")
            if not sha or sha == "unknown":
                return App("unknown", port, endpoint.version_path,
                           why=f"what answers on port {port} names no commit")
            return App("served", port, endpoint.version_path, sha, str((body or {}).get("built_at") or ""))
    rows = processes()
    if rows is None:
        return App("unknown", port, why="the running processes could not be read")
    starts = [r.started for r in preflight.served_from(row.path, rows) if r.name.lower().startswith("python")]
    if starts:
        return App("unknown", port, why="a Python process runs from it, but no declared port answers for it",
                   since=min(starts))
    return App("none", port, endpoint.version_path if endpoint else "")


def _started_before(built_at: str, installed_at: float) -> bool:
    try:
        return datetime.fromisoformat(built_at).timestamp() < installed_at
    except ValueError:
        return False


def assess(row: PinnedRepo, pin: str, app: App) -> Live:
    """``row``'s state against ``pin``, the base's pin, with its app as ``app`` found it."""
    release, installed_at, why = installed_release(row)
    running = {"served": True, "none": False}.get(app.state)
    base = {"pin": pin, "installed": release, "served": app.sha, "running": running}
    if not release:
        return Live(UNKNOWN, why=why, **base)
    if version(release) < version(pin):
        return Live(BEHIND, why=f"{release} is installed, {pin} is pinned", **base)
    if version(release) > version(pin):
        return Live(UNKNOWN, why=f"{release} is installed, which is past the pinned {pin}", **base)
    if app.state == "unknown":
        if not app.since:
            return Live(UNKNOWN, why=app.why, **base)
        # A process started since the install imports the new release: a passing script, or an app
        # already restarted. Only one older than the install can still hold the old one.
        if app.since < installed_at:
            return Live(BEHIND, why=f"a Python process started before {release} was installed still runs from it; "
                                    "restart it", **base)
        return Live(LIVE, **base)
    if app.state == "none":
        return Live(LIVE, **base)
    text = run_git(row.path, ["show", f"{app.sha}:{row.settings.requirements}"])
    served_pin = None if text is None else pinned(row.package, text)
    if served_pin is None:
        return Live(UNKNOWN, why=f"the pin at the served commit {app.sha} could not be read", **base)
    if version(served_pin) < version(pin):
        return Live(BEHIND, why=f"the app serves {app.sha}, which pins {served_pin}", **base)
    if _started_before(app.built_at, installed_at):
        return Live(BEHIND, why=f"the app started before {release} was installed", **base)
    return Live(LIVE, **base)

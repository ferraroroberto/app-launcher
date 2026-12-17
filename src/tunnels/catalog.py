"""Which tunnels exist on this PC, and which cloudflared processes are running them.

A tunnel is an app folder holding ``webapp/cloudflared.yml``: the apps
registry's folders, plus this launcher's own. Its id is the folder name.
Paths are compared resolved and case-folded, because one folder can be
reached through a junction under another drive letter, and the registry and
a process's command line need not spell it the same way.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional

import psutil

from src._tunnel_config import read_tunnel_hostname
from src.registry import load_registry

logger = logging.getLogger(__name__)

PROJECT_ROOT = Path(__file__).resolve().parents[2]
CONFIG_RELPATH = Path("webapp") / "cloudflared.yml"
SWITCH_RELPATH = Path("webapp") / "tunnel_switch.json"
#: The launcher's tray opens its own tunnel on every boot, because the voice
#: connector answers through it; nothing here can switch it.
ALWAYS_ON = frozenset({"app-launcher"})


def _key(path: Path) -> str:
    try:
        path = path.resolve()
    except OSError:
        pass
    return str(path).casefold()


@dataclass(frozen=True)
class Tunnel:
    id: str
    name: str
    project_dir: Path
    hostname: Optional[str]
    always_on: bool

    @property
    def config_path(self) -> Path:
        return self.project_dir / CONFIG_RELPATH

    @property
    def switch_path(self) -> Path:
        return self.project_dir / SWITCH_RELPATH

    @property
    def key(self) -> str:
        return _key(self.config_path)


def _candidate_dirs(registry_path: Optional[Path]) -> List[Path]:
    dirs: List[Path] = []
    for entry in load_registry(registry_path).apps:
        raw = entry.project_dir or (str(Path(entry.bat_path).parent) if entry.bat_path else "")
        if raw.strip():
            dirs.append(Path(raw))
    dirs.append(PROJECT_ROOT)
    return dirs


def list_tunnels(registry_path: Optional[Path] = None) -> List[Tunnel]:
    """Every folder with a cloudflared config, once each, sorted by id."""
    seen: Dict[str, Tunnel] = {}
    for folder in _candidate_dirs(registry_path):
        config = folder / CONFIG_RELPATH
        if not config.is_file():
            continue
        key = _key(config)
        if key in seen:
            continue
        tid = folder.resolve().name if folder.exists() else folder.name
        seen[key] = Tunnel(
            id=tid,
            name=tid,
            project_dir=folder,
            hostname=read_tunnel_hostname(config),
            always_on=tid in ALWAYS_ON,
        )
    return sorted(seen.values(), key=lambda t: (not t.always_on, t.id))


def find(tunnel_id: str, registry_path: Optional[Path] = None) -> Optional[Tunnel]:
    return next((t for t in list_tunnels(registry_path) if t.id == tunnel_id), None)


@dataclass(frozen=True)
class Proc:
    pid: int
    started: float


@dataclass(frozen=True)
class LiveState:
    """The running cloudflared processes by config; ``complete`` is false when
    one could not be read, so a tunnel not found is unknown rather than off."""

    by_config: Dict[str, Proc]
    complete: bool

    def find(self, tunnel: Tunnel) -> Optional[Proc]:
        return self.by_config.get(tunnel.key)


def _config_arg(cmdline: List[str]) -> Optional[str]:
    for i, arg in enumerate(cmdline):
        if arg == "--config" and i + 1 < len(cmdline):
            return cmdline[i + 1]
        if arg.startswith("--config="):
            return arg.split("=", 1)[1]
    return None


def live_state() -> LiveState:
    """Read every running cloudflared's ``--config``: a read, never a signal."""
    found: Dict[str, Proc] = {}
    complete = True
    try:
        procs = list(psutil.process_iter(["name"]))
    except (psutil.Error, OSError) as exc:
        logger.warning(f"⚠️ tunnels: process list unreadable: {exc}")
        return LiveState({}, False)
    for proc in procs:
        name = (proc.info.get("name") or "").casefold()
        if not name.startswith("cloudflared"):
            continue
        try:
            cmdline = proc.cmdline()
            started = proc.create_time()
        except psutil.NoSuchProcess:
            continue
        except (psutil.Error, OSError) as exc:
            logger.warning(f"⚠️ tunnels: cloudflared pid {proc.pid} unreadable: {exc}")
            complete = False
            continue
        config = _config_arg(cmdline)
        if config:
            found[_key(Path(config))] = Proc(proc.pid, started)
    return LiveState(found, complete)

"""Which project folders pin a package, at which version, and each one's own sync settings.

A repo is found by its pin line: the requirements file (``requirements.txt`` unless the
package's table says otherwise) holds ``<package> @ ...<tag_prefix><X.Y.Z>...``.
Its settings come from the same ``.fleet.toml`` table project-scaffolding's update bot reads
for that package (``[ratchets_update]``, ``[helpers_update]``), so one committed switch
decides both: ``auto_merge`` (off unless the table says true), ``source``, ``base``, ``gate``
and ``gate_timeout``. A table that cannot be read leaves the row listed with auto-merge
unknown and the reason, never a guess, and nothing merges itself.
"""

from __future__ import annotations

import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from src.package_sync.pins import PACKAGES, Package, pin_spec, pinned
from src.scanner import ProjectDir

DEFAULT_REQUIREMENTS = "requirements.txt"
#: A repo's full gate can take most of an hour on a loaded machine; past this it is reported unknown.
DEFAULT_GATE_TIMEOUT_S = 3600


@dataclass(frozen=True)
class Settings:
    auto_merge: Optional[bool] = False  # None: the table could not be read
    requirements: str = DEFAULT_REQUIREMENTS
    source: str = ""  # empty: the package's own source
    base: str = ""  # empty: the repo's default branch
    gate: Tuple[str, ...] = ()  # empty: the repo's verify-before-ship script, else its ratchets
    gate_timeout: int = DEFAULT_GATE_TIMEOUT_S
    error: str = ""  # why the table could not be read


@dataclass(frozen=True)
class PinnedRepo:
    id: str
    name: str
    path: Path
    package: Package
    pinned: str
    spec: str  # the pin line as it stands
    settings: Settings = field(default_factory=Settings)

    @property
    def source(self) -> str:
        return self.settings.source or self.package.source


def _str(table: Dict[str, Any], name: str, key: str, default: str) -> str:
    value = table.get(key, default)
    if not isinstance(value, str):
        raise ValueError(f"[{name}] {key} must be a string")
    # ``source`` and ``base`` reach git as arguments, where a leading dash is an option.
    if value.startswith("-"):
        raise ValueError(f"[{name}] {key} must not start with a dash")
    return value


def read_settings(repo: Path, name: str) -> Settings:
    """The repo's ``[name]`` table; the defaults, with the reason, when it cannot be read."""
    path = repo / ".fleet.toml"
    if not path.is_file():
        return Settings()
    try:
        table = tomllib.loads(path.read_text(encoding="utf-8")).get(name, {})
        if not isinstance(table, dict):
            raise ValueError(f"[{name}] is not a table")
        auto_merge = table.get("auto_merge", False)
        if not isinstance(auto_merge, bool):
            raise ValueError(f"[{name}] auto_merge must be true or false")
        gate = table.get("gate", [])
        if not isinstance(gate, list) or not all(isinstance(g, str) for g in gate):
            raise ValueError(f"[{name}] gate must be a list of strings")
        timeout = table.get("gate_timeout", DEFAULT_GATE_TIMEOUT_S)
        if not isinstance(timeout, int) or isinstance(timeout, bool) or timeout <= 0:
            raise ValueError(f"[{name}] gate_timeout must be a positive number of seconds")
        return Settings(
            auto_merge=auto_merge,
            requirements=_str(table, name, "requirements", DEFAULT_REQUIREMENTS),
            source=_str(table, name, "source", ""),
            base=_str(table, name, "base", ""),
            gate=tuple(gate),
            gate_timeout=timeout,
        )
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError, ValueError) as exc:
        return Settings(auto_merge=None, error=f".fleet.toml could not be read ({exc})")


def pinned_repos(projects: Sequence[ProjectDir], packages: Sequence[Package] = PACKAGES) -> List[PinnedRepo]:
    """One row per project folder and package it pins, A to Z by folder name."""
    rows: List[PinnedRepo] = []
    for project in projects:
        for package in packages:
            settings = read_settings(project.project_dir, package.table)
            try:
                text = (project.project_dir / settings.requirements).read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                continue
            ver = pinned(package, text)
            if ver is not None:
                rows.append(PinnedRepo(project.id, project.name, project.project_dir, package, ver,
                                       pin_spec(package, text) or "", settings))
    return sorted(rows, key=lambda r: (r.name.lower(), r.package.name))


def find(rows: Sequence[PinnedRepo], project_id: str, package: Optional[str] = None) -> Optional[PinnedRepo]:
    for row in rows:
        if row.id == project_id and (package is None or row.package.name == package):
            return row
    return None

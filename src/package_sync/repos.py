"""Which project folders pin a package, at which version, and each one's own update settings.

A repo is found by its pin line: the requirements file (``requirements.txt`` unless its
``[ratchets_update] requirements`` says otherwise) holds ``<package> @ ...<tag_prefix><X.Y.Z>...``.
Its settings come from the same ``.fleet.toml`` table project-scaffolding's update bot reads:
``auto_merge`` (off unless the table says true) and ``source``. A table that cannot be read
leaves the row listed with auto-merge unknown and the reason, never a guess.
"""

from __future__ import annotations

import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

from src.package_sync.pins import PACKAGES, Package, pinned
from src.scanner import ProjectDir

TABLE = "ratchets_update"
DEFAULT_REQUIREMENTS = "requirements.txt"


@dataclass(frozen=True)
class Settings:
    auto_merge: Optional[bool] = False  # None: the table could not be read
    requirements: str = DEFAULT_REQUIREMENTS
    source: str = ""  # empty: the package's own source
    error: str = ""  # why the table could not be read


@dataclass(frozen=True)
class PinnedRepo:
    id: str
    name: str
    path: Path
    package: Package
    pinned: str
    settings: Settings = field(default_factory=Settings)

    @property
    def source(self) -> str:
        return self.settings.source or self.package.source


def _str(table: Dict[str, Any], key: str, default: str) -> str:
    value = table.get(key, default)
    if not isinstance(value, str):
        raise ValueError(f"[{TABLE}] {key} must be a string")
    return value


def read_settings(repo: Path) -> Settings:
    """The repo's ``[ratchets_update]`` table; the defaults, with the reason, when it cannot be read."""
    path = repo / ".fleet.toml"
    if not path.is_file():
        return Settings()
    try:
        table = tomllib.loads(path.read_text(encoding="utf-8")).get(TABLE, {})
        if not isinstance(table, dict):
            raise ValueError(f"[{TABLE}] is not a table")
        auto_merge = table.get("auto_merge", False)
        if not isinstance(auto_merge, bool):
            raise ValueError(f"[{TABLE}] auto_merge must be true or false")
        source = _str(table, "source", "")
        # The value reaches ``git ls-remote`` as an argument, where a leading dash is an option.
        if source.startswith("-"):
            raise ValueError(f"[{TABLE}] source must not start with a dash")
        return Settings(
            auto_merge=auto_merge,
            requirements=_str(table, "requirements", DEFAULT_REQUIREMENTS),
            source=source,
        )
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError, ValueError) as exc:
        return Settings(auto_merge=None, error=f".fleet.toml could not be read ({exc})")


def pinned_repos(projects: Sequence[ProjectDir], packages: Sequence[Package] = PACKAGES) -> List[PinnedRepo]:
    """One row per project folder and package it pins, A to Z by folder name."""
    rows: List[PinnedRepo] = []
    for project in projects:
        settings = read_settings(project.project_dir)
        req = project.project_dir / settings.requirements
        try:
            text = req.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        for package in packages:
            ver = pinned(package, text)
            if ver is not None:
                rows.append(PinnedRepo(project.id, project.name, project.project_dir, package, ver, settings))
    return sorted(rows, key=lambda r: (r.name.lower(), r.package.name))

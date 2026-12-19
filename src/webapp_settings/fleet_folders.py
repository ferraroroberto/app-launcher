"""Where the fleet's folders default to: the machine's recorded answer, else beside this checkout.

``src/fleet_paths.py`` reads the answer the config repo's installer wrote. A machine
with none yet (or an unusable one) keeps the folder next to this repo, so a fresh clone
works before any installer ran.
"""

from __future__ import annotations

import logging
from pathlib import Path

from src import fleet_paths

logger = logging.getLogger(__name__)

_CHECKOUT_PARENT = Path(__file__).resolve().parents[2].parent
LIFE_OS_REPO = "life-os"  # term-app-exempt: the repo folder name the default resolves


def _resolved_or_sibling(resolved: fleet_paths.Resolved, sibling: Path) -> str:
    if resolved.path is not None:
        return str(resolved.path)
    logger.debug("fleet path %s unresolved (%s); using the folder beside this checkout", resolved.name, resolved.reason)
    return str(sibling)


def default_projects_dir() -> str:
    """The fleet root, so every sibling repo is visible."""
    return _resolved_or_sibling(fleet_paths.fleet_root(), _CHECKOUT_PARENT)


def default_life_os_dir() -> str:
    """The Life OS engine repo under the fleet root."""
    return _resolved_or_sibling(fleet_paths.repo(LIFE_OS_REPO), _CHECKOUT_PARENT / LIFE_OS_REPO)


def default_fleet_config_dir() -> str:
    """The config repo, under whatever name this machine gave it."""
    return _resolved_or_sibling(fleet_paths.config_home(), _CHECKOUT_PARENT / "fleet-config")

"""Where the fleet's repositories live on this machine.

Fleet code that needs a sibling repo (a shared helper, another app's
checkout, a scratch folder beside the repos) asks this module for the root
instead of spelling a drive letter, so the same code runs unchanged on a
machine whose repos sit somewhere else. The conventions ratchet's
``no-drive-path`` rule is what stops a new drive literal from creeping back.

This is the ``Path``-returning, raising face of ``fleet_paths``
(docs/fleet-paths.md), kept so every caller of ``fleet_root()`` and
``FleetRootError`` keeps working. Resolution order, highest precedence first:

1. ``fleet_paths``: the ``FLEET_ROOT`` environment variable, then the
   ``fleet_root`` key of ``$FLEET_HOME/fleet.toml`` (``~/.fleet/fleet.toml``
   when ``FLEET_HOME`` is unset).
2. The older machine-local config file ``$XDG_CONFIG_HOME/fleet/fleet.toml``
   (``~/.config/fleet/fleet.toml`` when ``XDG_CONFIG_HOME`` is unset), key
   ``root``. It lives in the user's home, never in a repo, because the root
   is a fact about the machine rather than about any checkout.
3. The parent of the repo holding the nearest ``.fleet.toml`` above this
   file (``fleet_paths``' marker walk).
4. The parent of the git checkout holding this file. A repo cloned at
   ``<root>/<repo>`` (or a sibling worktree ``<root>/<repo>-wt-<N>``) finds
   ``<root>`` with no setup at all.

Each step either yields an existing absolute directory or raises
``FleetRootError`` naming the step and the value it read. A set-but-wrong
value never falls through to the next step: a typo in ``FLEET_ROOT`` or an
unusable ``fleet.toml`` must surface, not quietly resolve to wherever the
checkout happens to be. When no step applies (no variable, no config, and
this file is not inside a git checkout), the error says so rather than
guessing a path.

Vendor-verbatim beside ``src/fleet_paths.py`` (manifest key ``fleet_root``
requires ``fleet_paths``): adopters copy both files byte-identical into their
own ``src/``. Stdlib-only and side-effect-free at import; resolution happens
per call so a test or a long-lived process sees a changed environment. It
imports on Python 3.9 (``google_oauth`` needs ``fleet_config_path`` there);
reading either config file needs 3.11+ (``tomllib``).
"""

from __future__ import annotations

import os
from pathlib import Path

from .fleet_paths import FLEET_FILE, FLEET_ROOT_ENV, fleet_home
from .fleet_paths import fleet_root as _resolve_fleet_root

CONFIG_KEY = "root"
# `fleet_paths` names the step that answered in `Resolved.source`; its last step is the marker walk.
_MARKER_SOURCE = "marker:"


class FleetRootError(RuntimeError):
    """The fleet root could not be established; the message names the step."""


def fleet_config_path() -> Path:
    """The older machine-local config file consulted after ``fleet.toml`` under ``~/.fleet``."""
    base = os.environ.get("XDG_CONFIG_HOME", "").strip()
    config_home = Path(base) if base else Path.home() / ".config"
    return config_home / "fleet" / "fleet.toml"


def _checked(raw: str, source: str) -> Path:
    path = Path(raw).expanduser()
    if not path.is_absolute():
        raise FleetRootError(f"{source} is not an absolute path: {raw!r}")
    if not path.is_dir():
        raise FleetRootError(f"{source} is not an existing directory: {raw!r}")
    return path


def _from_config(config: Path) -> Path | None:
    if not config.is_file():
        return None
    # 3.11+: imported here so ``fleet_config_path`` stays importable on 3.9.
    import tomllib

    try:
        data = tomllib.loads(config.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
        raise FleetRootError(f"cannot read fleet config {config}: {exc}") from exc
    if CONFIG_KEY not in data:
        return None
    value = data[CONFIG_KEY]
    if not isinstance(value, str) or not value.strip():
        raise FleetRootError(f"{config} key {CONFIG_KEY!r} must be a non-empty string")
    return _checked(value.strip(), f"{config} key {CONFIG_KEY!r}")


def _checkout_parent(anchor: Path) -> Path | None:
    # A worktree or submodule has a `.git` file rather than a folder; both mark
    # the checkout root.
    for folder in anchor.resolve().parents:
        if (folder / ".git").exists():
            return folder.parent
    return None


def _answered_unusable() -> bool:
    """Whether ``fleet_paths`` had a variable or a ``fleet.toml`` to read, so an unknown result is a bad value."""
    return bool(os.environ.get(FLEET_ROOT_ENV, "").strip()) or (fleet_home() / FLEET_FILE).is_file()


def fleet_root(*, anchor: Path | None = None) -> Path:
    """Resolve the directory that holds the fleet's repositories.

    ``anchor`` is the file whose marker and git checkout steps 3 and 4 start
    from; it defaults to this module, so callers normally pass nothing.
    """
    start = anchor if anchor is not None else Path(__file__)
    resolved = _resolve_fleet_root(anchor=start)
    if resolved.path is not None and not resolved.source.startswith(_MARKER_SOURCE):
        return resolved.path
    if resolved.path is None and _answered_unusable():
        raise FleetRootError(resolved.reason)
    config = fleet_config_path()
    from_config = _from_config(config)
    if from_config is not None:
        return from_config
    if resolved.path is not None:
        return resolved.path
    parent = _checkout_parent(start)
    if parent is not None:
        return parent
    raise FleetRootError(
        f"fleet root not resolvable: ${FLEET_ROOT_ENV} is unset, {fleet_home() / FLEET_FILE} has no "
        f"'fleet_root' key, {config} has no {CONFIG_KEY!r} key, and {start} is not inside a git checkout"
    )

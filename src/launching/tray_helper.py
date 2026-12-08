"""Where this checkout finds ``tray_lifecycle.ps1``, the one helper that reclaims ports and restarts the tray.

A PC with fleet-config's install has the shared copy under ``~/.claude/tray``; a PC without it
still has this repo's own vendored copy, so the app restarts itself either way. Every caller asks
:func:`resolve` instead of building either path, so the lookup order lives in one place and
``tray.bat`` (which does the same shared-then-vendored lookup in batch) has one Python mirror.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

PROJECT_ROOT = Path(__file__).resolve().parents[2]

HELPER_NAME = "tray_lifecycle.ps1"
SHARED, VENDORED, UNKNOWN = "shared", "vendored", "unknown"

# The same two locations as batch text, for the autostart wrapper, whose precondition check runs in cmd.
SHARED_BAT_PATH = r"%USERPROFILE%\.claude\tray\tray_lifecycle.ps1"
VENDORED_BAT_RELATIVE = r"scripts\tray_lifecycle.ps1"


@dataclass(frozen=True)
class TrayHelper:
    """The resolved helper: ``path`` is ``None`` exactly when ``source`` is :data:`UNKNOWN`."""

    path: Optional[Path]
    source: str
    shared: Path
    vendored: Path

    @property
    def found(self) -> bool:
        return self.path is not None

    def missing_reason(self) -> str:
        """Why no helper could be used, naming both places it looked."""
        return (
            f"no tray helper found: looked for the shared copy at {self.shared} "
            f"(fleet-config's install provides it) and this repo's own copy at {self.vendored}"
        )


def shared_path(home: Optional[Path] = None) -> Path:
    base = home if home is not None else Path(os.environ.get("USERPROFILE") or Path.home())
    return base / ".claude" / "tray" / HELPER_NAME


def vendored_path(root: Path = PROJECT_ROOT) -> Path:
    return root / "scripts" / HELPER_NAME


def resolve(*, home: Optional[Path] = None, root: Path = PROJECT_ROOT) -> TrayHelper:
    """The shared copy when it exists, else the vendored one, else :data:`UNKNOWN`.

    Read fresh on every call, never cached: an install that lands the shared copy later is
    picked up on the next reclaim without a tray restart.
    """
    shared, vendored = shared_path(home), vendored_path(root)
    if shared.is_file():
        return TrayHelper(shared, SHARED, shared, vendored)
    if vendored.is_file():
        return TrayHelper(vendored, VENDORED, shared, vendored)
    return TrayHelper(None, UNKNOWN, shared, vendored)

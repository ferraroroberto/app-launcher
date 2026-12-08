"""The note shown when fleet-config's hook state is absent from this PC.

Fleet-config's hooks, statusline and skills write the files under ``~/.claude/hooks/state``;
nothing in this repo does, and there is no copy to vendor. A PC without fleet-config therefore
has no such folder, and a reader that treated that as an empty list would show "no sessions"
or "no plan" as a fact. Each reader calls :func:`missing_note` where it already degrades and
passes the text on, so the answer reads "unknown, needs fleet-config" instead.
"""

from __future__ import annotations

from pathlib import Path
from typing import Optional

NEEDS_FLEET_CONFIG = "Needs fleet-config: its hooks and skills write this, and none has yet."


def missing_note(path: Path, *, folder_only: bool = False) -> Optional[str]:
    """The note when ``path`` is absent, else ``None``.

    ``folder_only`` is for a file whose absence is a real answer once fleet-config is installed
    (no chief plan written yet): only a missing folder then means fleet-config is not there.
    A file that exists but cannot be read is a different fault and gets no note.
    """
    if not path.parent.exists():
        return NEEDS_FLEET_CONFIG
    if not folder_only and not path.exists():
        return NEEDS_FLEET_CONFIG
    return None

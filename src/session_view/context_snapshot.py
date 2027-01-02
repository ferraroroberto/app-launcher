"""A conversation's last reported context-window use, from its statusline's file.

The fleet statusline writes ``session-context/<conversation id>.json`` beside
the sessions state file on every render, with the agent's own
``used_percentage``. Reading one small file per session is what lets the
sessions list carry the figure for every row; the open session's header reads
the terminal screen instead (:mod:`src.session_view.screen.statusline_context`).

``None`` is unknown, never zero: no file (an agent without that statusline),
an unreadable one, or a null figure (early in a session, or right after
``/compact``).
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Optional

from src._json_io import read_text_held

SNAPSHOT_DIRNAME = "session-context"

# The writer's own id rule; anything else could name a path outside the folder.
_CONVERSATION_ID_RE = re.compile(r"[A-Za-z0-9_-]{1,128}")


def read_percent(sessions_state_file: Path, conversation_id: str) -> Optional[int]:
    """The whole percentage last reported for ``conversation_id``, or ``None``."""
    if not _CONVERSATION_ID_RE.fullmatch(conversation_id):
        return None
    path = sessions_state_file.with_name(SNAPSHOT_DIRNAME) / f"{conversation_id}.json"
    try:
        used = json.loads(read_text_held(path))["used_percentage"]
        # The statusline rounds the same way, so the row and the header agree.
        return None if used is None else round(used)
    except (OSError, ValueError, KeyError, TypeError, OverflowError):
        return None

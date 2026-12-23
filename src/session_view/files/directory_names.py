"""Folder names as the session-host and Claude Code each spell them.

The session-host launches a session in the folder as the launcher was told
it, while Claude Code records the folder's real location when that path is a
junction, so the same folder arrives under two names and a plain string
comparison calls them different.
"""

from __future__ import annotations

import os
from typing import Any


def normalize_dir(raw: Any) -> str:
    """One spelling's comparable form: forward slashes, no trailing slash,
    lower case."""
    return str(raw or "").replace("\\", "/").rstrip("/").lower()


def canonical_dir(raw: Any) -> str:
    """:func:`normalize_dir` of the folder's real location, so a junction and
    its target compare equal. A path that cannot be resolved keeps its own
    spelling."""
    text = str(raw or "")
    if not text:
        return ""
    try:
        return normalize_dir(os.path.realpath(text))
    except (OSError, ValueError):
        return normalize_dir(text)


def same_directory(left: Any, right: Any) -> bool:
    """Whether two spellings name one folder: equal as written, else equal
    once junctions and links are resolved."""
    if normalize_dir(left) == normalize_dir(right):
        return True
    canonical = canonical_dir(left)
    return bool(canonical) and canonical == canonical_dir(right)

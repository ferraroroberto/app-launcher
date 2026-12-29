"""Session names waiting for their Life OS conversation to be recorded.

A rename is the session's, held in the session host's memory; a conversation's
title is written beside its capture, which Life OS records only once the
conversation has turns. A name given before then is kept here, on disk, until
``app/webapp/routers/life_os/life_os_names.py`` can write it onto the capture.

Store: :data:`PENDING_NAMES_FILE`, gitignored, atomically replaced:
``{<launcher session id>: {"title", "sids": [<conversation id>], "at": <epoch>}}``.
"""

from __future__ import annotations

import logging
import threading
import time
from pathlib import Path
from typing import Any, Dict, Iterable, Optional

from src import runtime_files
from src._json_io import atomic_write_json, read_json_or

logger = logging.getLogger(__name__)

PROJECT_ROOT = Path(__file__).resolve().parents[2]
PENDING_NAMES_FILE = PROJECT_ROOT / "webapp" / "life-os-pending-names.json"  # term-app-exempt: a live state file's name
# A name whose conversation was never recorded is dropped after this.
MAX_AGE_SECONDS = 14 * 24 * 3600

_lock = threading.Lock()


def read(path: Optional[Path] = None) -> Dict[str, Dict[str, Any]]:
    """Every waiting name by session id; ``{}`` with no store or an unreadable one."""
    data = read_json_or(
        Path(path or PENDING_NAMES_FILE), {}, "Life OS pending names", expect=dict)
    return {str(key): value for key, value in data.items()
            if isinstance(value, dict) and value.get("title")}


def _write(target: Path, entries: Dict[str, Dict[str, Any]]) -> None:
    try:
        runtime_files.make_dirs(target.parent)
        atomic_write_json(target, entries)
    except OSError as exc:
        logger.warning("⚠️ Life OS pending name not stored: %s", exc.__class__.__name__)


def remember(session_id: str, title: str, path: Optional[Path] = None) -> None:
    """Keep ``title`` for ``session_id``; a later name replaces an earlier one."""
    target = Path(path or PENDING_NAMES_FILE)
    with _lock:
        entries = read(target)
        previous = entries.get(session_id) or {}
        entries[session_id] = {
            "title": title, "sids": previous.get("sids") or [], "at": time.time(),
        }
        _write(target, entries)


def note_conversations(session_id: str, sids: Iterable[str], path: Optional[Path] = None) -> None:
    """Record which conversations a waiting session has been seen on."""
    target = Path(path or PENDING_NAMES_FILE)
    with _lock:
        entries = read(target)
        entry = entries.get(session_id)
        if entry is None:
            return
        entry["sids"] = sorted(set(sids))
        _write(target, entries)


def forget(session_id: str, path: Optional[Path] = None, *, title: Optional[str] = None) -> None:
    """Drop one waiting name. With ``title``, only while it is still that name,
    so a rename made while the old one was being written is not lost."""
    target = Path(path or PENDING_NAMES_FILE)
    with _lock:
        entries = read(target)
        entry = entries.get(session_id)
        if entry is None or (title is not None and entry.get("title") != title):
            return
        del entries[session_id]
        _write(target, entries)

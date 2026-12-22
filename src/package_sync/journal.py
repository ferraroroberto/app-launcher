"""The package sync journal: one JSON line per repo a run reached, kept in the runtime data root.

It is the record a person reads after a run, and the one place a revert finds the version a
repo was moved from: the last merged move of that repo and package whose target is what the
repo pins now.
"""

from __future__ import annotations

import json
import logging
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from src import runtime_files
from src.runtime_data import runtime_data_dir

logger = logging.getLogger(__name__)

_LOCK = threading.Lock()
#: The journal a page reads back is the tail; older lines stay in the file.
READ_LIMIT = 500


def journal_path() -> Path:
    return runtime_data_dir("app-launcher") / "package-sync-journal.jsonl"


def log_dir() -> Path:
    """Where each repo's gate output is kept, one file per move."""
    return runtime_data_dir("app-launcher") / "package-sync-logs"


def append(entry: Dict[str, Any], path: Optional[Path] = None) -> None:
    """Add one line; a journal that cannot be written is logged, never raised into the run."""
    target = path or journal_path()
    line = {"at": datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"), **entry}
    try:
        runtime_files.make_dirs(target.parent)
        with _LOCK, runtime_files.open_for_write(target, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(line, ensure_ascii=False) + "\n")
    except (OSError, ValueError) as exc:
        logger.warning("⚠️ package sync: the journal could not be written (%s)", exc)


def read(path: Optional[Path] = None) -> List[Dict[str, Any]]:
    """The last :data:`READ_LIMIT` lines, oldest first; unreadable lines are left out."""
    target = path or journal_path()
    try:
        lines = target.read_text(encoding="utf-8").splitlines()[-READ_LIMIT:]
    except FileNotFoundError:
        return []
    except (OSError, UnicodeDecodeError) as exc:
        logger.warning("⚠️ package sync: the journal could not be read (%s)", exc)
        return []
    out = []
    for raw in lines:
        try:
            row = json.loads(raw)
        except ValueError:
            continue
        if isinstance(row, dict):
            out.append(row)
    return out


def revert_target(entries: List[Dict[str, Any]], repo: str, package: str, pinned: str) -> Optional[str]:
    """The version ``repo`` was moved from, when its last merged move of ``package`` ended at ``pinned``."""
    for row in reversed(entries):
        if row.get("repo") != repo or row.get("package") != package or row.get("outcome") != "merged":
            continue
        return row.get("from") if row.get("to") == pinned and isinstance(row.get("from"), str) else None
    return None

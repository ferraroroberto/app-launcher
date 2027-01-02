"""Named playbooks: a lane's dispatch brief kept so the next similar task starts from it.

A chief-dispatched lane reads one brief (:mod:`src.chief.lanes.dispatch_brief`), and a
brief that worked is otherwise lost once its uuid-named file ages out. Two small
stores sit beside those files, in :data:`dispatch_brief.BRIEFS_DIR`
(machine-local and gitignored with them; the directory's ``*.md`` pruning never
touches a ``.json`` file):

- ``lane-briefs.json``: the brief each issue's lane was last started with, keyed
  ``<repo>#<number>``, bounded to the newest :data:`MAX_LANE_BRIEFS`. It is what
  a Done row's "Save as playbook" copies from, because the lane's own brief file
  is long gone by then, and what a session menu's Brief item shows.
- ``playbooks.json``: the named playbooks. A playbook is plain text, the brief
  as it was saved (editable afterwards), the issue it came from and when it was
  last used to pre-fill a dispatch.

Both files are read tolerantly: a missing or damaged file reads as empty and
never raises, so damage can only lose a saved text, never break a dispatch. A
failed write raises :class:`OSError` to the route.
"""

from __future__ import annotations

import logging
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from src import runtime_files
from src._json_io import atomic_write_json, read_json_or
from src.chief.lanes import dispatch_brief

logger = logging.getLogger(__name__)

MAX_LANE_BRIEFS = 100
MAX_PLAYBOOKS = 100
MAX_NAME_CHARS = 60

# Two devices saving at once must union, not overwrite each other.
_lock = threading.Lock()

# The ledger's keys and the file state they were read at: the sessions poll asks
# for them every few seconds, and the texts behind them run to megabytes.
_keys_read: Optional[Tuple[Tuple[str, int, int], List[str]]] = None


class PlaybookError(ValueError):
    """A playbook request that must be refused; ``status`` is the HTTP code."""

    def __init__(self, status: int, detail: str) -> None:
        super().__init__(detail)
        self.status = status
        self.detail = detail


def _lane_file() -> Path:
    return dispatch_brief.BRIEFS_DIR / "lane-briefs.json"


def _playbooks_file() -> Path:
    return dispatch_brief.BRIEFS_DIR / "playbooks.json"


def lane_key(repo: str, number: int) -> str:
    return f"{repo.strip().lower()}#{int(number)}"


def _read_dict(path: Path, label: str) -> Dict[str, Dict[str, Any]]:
    raw = read_json_or(path, {}, label, expect=dict)
    return {
        k: v for k, v in raw.items()
        if isinstance(k, str) and isinstance(v, dict) and isinstance(v.get("text"), str)
    }


def _write(path: Path, payload: Dict[str, Any]) -> None:
    runtime_files.make_dirs(path.parent)
    atomic_write_json(path, payload)


# ------------------------------------------------------------ lane briefs

def record_lane_brief(
    repo: str, number: int, text: str, now: Optional[float] = None
) -> None:
    """Remember the brief an issue's lane was just started with.

    Best effort: the lane is already running, so a store that cannot be written
    is logged and dropped rather than raised.
    """
    key = lane_key(repo, number)
    try:
        with _lock:
            ledger = _read_dict(_lane_file(), "lane briefs")
            ledger.pop(key, None)
            ledger[key] = {"text": text, "at": now if now is not None else time.time()}
            newest = sorted(ledger.items(), key=lambda kv: kv[1].get("at") or 0)
            _write(_lane_file(), dict(newest[-MAX_LANE_BRIEFS:]))
    except OSError as exc:
        logger.warning("⚠️ Lane brief for %s not recorded: %s", key, exc)


def lane_brief_keys() -> List[str]:
    """The ``<repo>#<number>`` of every lane whose brief is on file.

    The file is read again only once it has changed.
    """
    global _keys_read
    path = _lane_file()
    try:
        stat = path.stat()
    except OSError:
        return []
    stamp = (str(path), stat.st_mtime_ns, stat.st_size)
    known = _keys_read
    if known is not None and known[0] == stamp:
        return list(known[1])
    keys = sorted(_read_dict(path, "lane briefs"))
    # No keys may be a failed read, which the next call must try again.
    _keys_read = (stamp, keys) if keys else None
    return list(keys)


def lane_brief(repo: str, number: int) -> Optional[str]:
    """The brief an issue's lane was last started with, ``None`` when none is on file."""
    row = _read_dict(_lane_file(), "lane briefs").get(lane_key(repo, number))
    return row["text"] if row else None


# -------------------------------------------------------------- playbooks

def clean_name(raw: object) -> str:
    """The trimmed playbook name, or a 400 naming why it is not one."""
    if not isinstance(raw, str):
        raise PlaybookError(400, "name must be a string")
    name = " ".join(raw.split())
    if not name:
        raise PlaybookError(400, "name is empty")
    if len(name) > MAX_NAME_CHARS:
        raise PlaybookError(400, f"name too long: {len(name)} chars (max {MAX_NAME_CHARS})")
    return name


def _all() -> Dict[str, Dict[str, Any]]:
    return {
        k: v for k, v in _read_dict(_playbooks_file(), "playbooks").items()
        if isinstance(v.get("name"), str) and v["name"]
    }


def _meta(pid: str, row: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "id": pid,
        "name": row["name"],
        "source": row.get("source") or "",
        "saved_at": row.get("saved_at"),
        "last_used": row.get("last_used"),
        "chars": len(row["text"]),
    }


def list_playbooks() -> List[Dict[str, Any]]:
    """Every playbook without its text, the most recently used or saved first."""
    rows = [_meta(pid, row) for pid, row in _all().items()]
    rows.sort(key=lambda r: r["last_used"] or r["saved_at"] or 0, reverse=True)
    return rows


def get_playbook(pid: str) -> Optional[Dict[str, Any]]:
    """One playbook with its text, ``None`` when there is none by that id."""
    row = _all().get(pid)
    return {**_meta(pid, row), "text": row["text"]} if row else None


def _unique(rows: Dict[str, Dict[str, Any]], name: str, own_id: str = "") -> None:
    for pid, row in rows.items():
        if pid != own_id and row["name"].lower() == name.lower():
            raise PlaybookError(409, f"a playbook is already named {row['name']!r}")


def save_from_lane(
    repo: str, number: int, name: object, now: Optional[float] = None
) -> Dict[str, Any]:
    """Keep the brief an issue's lane was started with under ``name``."""
    clean = clean_name(name)
    key = lane_key(repo, number)
    with _lock:
        brief = _read_dict(_lane_file(), "lane briefs").get(key)
        if brief is None:
            raise PlaybookError(404, f"no brief is on file for {key}")
        rows = _all()
        if len(rows) >= MAX_PLAYBOOKS:
            raise PlaybookError(409, f"at most {MAX_PLAYBOOKS} playbooks: delete one first")
        _unique(rows, clean)
        pid = uuid.uuid4().hex[:12]
        rows[pid] = {
            "name": clean, "text": brief["text"], "source": key,
            "saved_at": now if now is not None else time.time(), "last_used": None,
        }
        _write(_playbooks_file(), rows)
    logger.info("ℹ️ Playbook %r saved from %s", clean, key)
    return _meta(pid, rows[pid])


def update_playbook(
    pid: str, *, name: object = None, text: object = None
) -> Dict[str, Any]:
    """Rename a playbook and/or replace its text; ``name`` and ``text`` each optional."""
    with _lock:
        rows = _all()
        row = rows.get(pid)
        if row is None:
            raise PlaybookError(404, "no such playbook")
        if name is not None:
            row["name"] = clean_name(name)
            _unique(rows, row["name"], pid)
        if text is not None:
            try:
                row["text"] = dispatch_brief.validate_brief(text)
            except dispatch_brief.BriefError as exc:
                raise PlaybookError(400, str(exc))
        _write(_playbooks_file(), rows)
    return _meta(pid, row)


def delete_playbook(pid: str) -> bool:
    """Remove a playbook; ``False`` when there was none by that id."""
    with _lock:
        rows = _all()
        if pid not in rows:
            return False
        del rows[pid]
        _write(_playbooks_file(), rows)
    logger.info("ℹ️ Playbook %s deleted", pid)
    return True


def mark_used(pid: str, now: Optional[float] = None) -> None:
    """Stamp a playbook as just used to pre-fill a dispatch. Best effort."""
    try:
        with _lock:
            rows = _all()
            if pid not in rows:
                return
            rows[pid]["last_used"] = now if now is not None else time.time()
            _write(_playbooks_file(), rows)
    except OSError as exc:
        logger.warning("⚠️ Playbook %s use not recorded: %s", pid, exc)

"""Where one Claude conversation id lives on this PC: its transcript, the
folder it ran in, and the Coding project that folder is.

The ``#resume/<id>`` link another app opens carries only the conversation id.
Claude Code files a conversation as ``~/.claude/projects/<cwd slug>/<id>.jsonl``,
so the id alone finds the file with one ``stat`` per project folder (a few
hundred on a busy box), and the ``cwd`` the transcript records names the
folder it ran in. A project hint, when the link carries one, is tried first
and skips the scan.

Which live session runs the conversation is answered in the router from the
session-host's list. Where that cannot say (several sessions share a folder and
none has a hook row), Claude Code's own per-process registry still names the
conversation each running process holds: :func:`registry_holders` and
:func:`pair_with_session` read it, so a conversation already running is never
started a second time.

Pure apart from the filesystem and process-table reads.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

import psutil

from src.registry import AppEntry
from src.session_view.files.directory_names import normalize_dir, same_directory
from src.session_view.reading import transcript_locate
from src.session_view.reading.claude_folders import claude_project_folders_all_spellings

_CONVERSATION_ID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
# A Claude process writes its registry entry 0.7-5.6 s after the session-host
# spawns it (measured across 14 live sessions here), so 30 s pairs a launch
# with its own entry and never with one started a minute apart.
_PAIR_SLOP_S = 30.0
# A registry entry is trusted only while its pid is a process that started
# when the entry says, so a reused pid never vouches for a finished session.
_PROC_START_SLOP_S = 60.0


@dataclass(frozen=True)
class Located:
    """A conversation's transcript, the folder it ran in (``""`` when the
    transcript names none), and the Coding project for that folder."""

    path: Path
    cwd: str
    entry: Optional[AppEntry]


def normalize_id(raw: object) -> Optional[str]:
    """The lower-case conversation id ``raw`` spells, ``None`` when it is not one."""
    text = str(raw or "").strip().lower()
    return text if _CONVERSATION_ID_RE.match(text) else None


def _in_folders(folders: Iterable[Path], name: str) -> Optional[Path]:
    for folder in folders:
        path = folder / name
        if path.is_file():
            return path
    return None


def find_transcript(conversation_id: str, hint_dir: str = "") -> Optional[Path]:
    """``<projects>/<folder>/<id>.jsonl``, the hinted project's folders first.

    ``None`` too when there is no projects folder at all (Claude Code has never
    run here). Raises :class:`OSError` when the folder exists but cannot be
    listed: that is not the same answer as "no such conversation".
    """
    name = f"{conversation_id}.jsonl"
    if hint_dir:
        found = _in_folders(claude_project_folders_all_spellings(hint_dir) or [], name)
        if found is not None:
            return found
    try:
        children = list(transcript_locate._CLAUDE_PROJECTS_DIR.iterdir())
    except FileNotFoundError:
        return None
    return _in_folders([c for c in children if c.is_dir()], name)


def _folder_slug(project_dir: str) -> str:
    return transcript_locate._CLAUDE_SLUG_RE.sub("-", normalize_dir(project_dir))


def owning_entry(path: Path, cwd: str, entries: List[AppEntry]) -> Optional[AppEntry]:
    """The Coding project the conversation ran in: by the recorded ``cwd``
    (as written, then with junctions resolved), else by the folder's own slug
    when the transcript names no ``cwd``."""
    rows = [e for e in entries if e.project_dir]
    if cwd:
        want = normalize_dir(cwd)
        exact = next((e for e in rows if normalize_dir(e.project_dir) == want), None)
        if exact is not None:
            return exact
        return next((e for e in rows if same_directory(cwd, e.project_dir)), None)
    folder = path.parent.name.lower()
    return next((e for e in rows if _folder_slug(str(e.project_dir)) == folder), None)


def locate(conversation_id: str, entries: List[AppEntry], hint: str = "") -> Optional[Located]:
    """Find ``conversation_id`` on this PC, ``None`` when no project folder
    holds it. ``hint`` is a Coding project id the link suggested; an unknown
    one is ignored, never an error. Raises :class:`OSError` as
    :func:`find_transcript` does."""
    hinted = next((e for e in entries if e.id == hint), None) if hint else None
    path = find_transcript(conversation_id, str(hinted.project_dir or "") if hinted else "")
    if path is None:
        return None
    cwd = transcript_locate._codex_cwd(path)
    return Located(path=path, cwd=cwd, entry=owning_entry(path, cwd, entries))


def _entry_start(record: Dict[str, Any]) -> Optional[float]:
    raw = record.get("startedAt")
    if not isinstance(raw, (int, float)):
        return None
    return raw / 1000.0 if raw > 1e11 else float(raw)


def _alive(record: Dict[str, Any]) -> bool:
    started = _entry_start(record)
    try:
        created = psutil.Process(int(record.get("pid"))).create_time()
    except (psutil.Error, TypeError, ValueError):
        return False
    return started is not None and abs(created - started) <= _PROC_START_SLOP_S


def running_registry() -> List[Dict[str, Any]]:
    """Claude Code's registry entries (``~/.claude/sessions/<pid>.json``) whose
    process is still running; empty when the folder can't be read."""
    try:
        paths = list(transcript_locate._CLAUDE_SESSIONS_DIR.glob("*.json"))
    except OSError:
        return []
    found: List[Dict[str, Any]] = []
    for path in paths:
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(record, dict) and _alive(record):
            found.append(record)
    return found


def _in_dirs(raw: Any, dirs: List[str]) -> bool:
    return not dirs or any(same_directory(raw, d) for d in dirs)


def registry_holders(
    conversation_id: str, dirs: List[str], registry: List[Dict[str, Any]]
) -> List[Dict[str, Any]]:
    """The running Claude processes in one of ``dirs`` whose registry entry
    names ``conversation_id``. The entry can lag a ``/resume`` typed inside
    that session, so a holder means "may be open", never "is not"."""
    return [
        r for r in registry
        if str(r.get("sessionId") or "").lower() == conversation_id and _in_dirs(r.get("cwd"), dirs)
    ]


def _near(a: Optional[float], b: Optional[float]) -> bool:
    return a is not None and b is not None and abs(a - b) <= _PAIR_SLOP_S


def pair_with_session(
    holder: Dict[str, Any], registry: List[Dict[str, Any]], sessions: List[Dict[str, Any]]
) -> Optional[Dict[str, Any]]:
    """The one launcher session ``holder``'s process is, by start time.

    Paired only both ways round: exactly one session in the holder's folder
    started within :data:`_PAIR_SLOP_S` of it, and no other running process
    in that folder started that close to the session. Sessions launched
    together (a boot's autostart) pair with nothing, and the caller then
    reports the conversation as busy instead of guessing.
    """
    cwd = holder.get("cwd")
    at = _entry_start(holder)
    near = [s for s in sessions if same_directory(s.get("project_dir"), cwd) and _near(transcript_locate._started_epoch(s), at)]
    if len(near) != 1:
        return None
    rivals = [
        r for r in registry
        if r is not holder and same_directory(r.get("cwd"), cwd) and _near(_entry_start(r), transcript_locate._started_epoch(near[0]))
    ]
    return near[0] if not rivals else None

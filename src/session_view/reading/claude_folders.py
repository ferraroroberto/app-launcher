"""Every Claude project folder one directory's conversations live in.

Claude Code files a conversation under the slug of the cwd *as spelled when
it ran*, so one directory reached by two paths (a drive that mirrors
another's folder, a junction) keeps its conversations in two folders. The
conversation list reads them all; the live-session correlation in
``transcript_locate`` keeps to the one spelling it was given.
"""

from __future__ import annotations

import itertools
import logging
from pathlib import Path, PurePath
from typing import Dict, List, Optional

from src._log_once import log_once
from src.session_view.files.directory_names import normalize_dir, same_directory
from src.session_view.reading import transcript_locate

logger = logging.getLogger(__name__)

# A folder's cwd never changes, so it is read once per folder name: listing a
# project's conversations runs on every resume-list poll, and a folder holds
# thousands of transcripts. Only a *found* cwd is cached, so a folder that
# was empty the first time is looked at again.
_CLAUDE_FOLDER_CWD: Dict[str, str] = {}
_CLAUDE_FOLDER_CWD_MAX = 1024
# Transcripts tried per folder before giving up on its cwd: the first rows of
# one can be mode records that carry none.
_CLAUDE_FOLDER_CWD_PROBES = 3
# One info line per alternate folder, so a list that reads two folders is
# diagnosable from the log without a line per poll.
_LOGGED_ALTERNATE_FOLDERS: "set[str]" = set()
_ALTERNATE_FOLDER_LOG_CAP = 64


def _claude_folder_cwd(folder: Path) -> str:
    """The normalized ``cwd`` a Claude project folder's transcripts record,
    ``""`` when none can be read."""
    cached = _CLAUDE_FOLDER_CWD.get(folder.name)
    if cached:
        return cached
    try:
        probes = itertools.islice(folder.glob("*.jsonl"), _CLAUDE_FOLDER_CWD_PROBES)
        cwd = next((c for c in (transcript_locate._codex_cwd(p) for p in probes) if c), "")
    except OSError:
        return ""
    if cwd:
        if len(_CLAUDE_FOLDER_CWD) >= _CLAUDE_FOLDER_CWD_MAX:
            _CLAUDE_FOLDER_CWD.clear()
        _CLAUDE_FOLDER_CWD[folder.name] = cwd
    return cwd


def claude_project_folders_all_spellings(project_dir: str) -> Optional[List[Path]]:
    """Every ``~/.claude/projects`` folder holding conversations of the
    directory ``project_dir`` names, whichever spelling they ran under, or
    None if the projects folder is unreadable.

    Claude Code files a conversation under the slug of the cwd *as spelled
    when it ran*, so one directory reached by two paths (a drive that mirrors
    another's folder, a junction) keeps its conversations in two folders.
    The project's own spelling's folders come first; any other folder whose
    name ends in the directory's own name is kept when the ``cwd`` its
    transcripts record is the same directory (:func:`same_directory`).
    """
    own = transcript_locate._claude_project_folders(project_dir)
    if own is None:
        return None
    tail = transcript_locate._CLAUDE_SLUG_RE.sub("-", PurePath(normalize_dir(project_dir)).name)
    if not tail:
        return own
    try:
        children = [c for c in transcript_locate._CLAUDE_PROJECTS_DIR.iterdir() if c.is_dir()]
    except OSError:
        return own
    taken = {f.name for f in own}
    others = [
        child for child in children
        if child.name not in taken
        and child.name.lower().endswith(tail)
        and same_directory(_claude_folder_cwd(child), project_dir)
    ]
    for child in others:
        log_once(
            _LOGGED_ALTERNATE_FOLDERS, child.name, _ALTERNATE_FOLDER_LOG_CAP, logger.info,
            "ℹ️ conversation list for a project also reads %s, the same directory under another spelling",
            child.name,
        )
    return own + others

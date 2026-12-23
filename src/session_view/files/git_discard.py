"""Discard working-tree changes for the Show changes panel.

The one writer beside the read-only :mod:`src.session_view.files.git_changes`: the
owner picks files in the panel, a confirmation names them, and this throws
their changes away.

* A file ``HEAD`` holds (modified, deleted, type change, conflict, a rename's
  old name) is restored to ``HEAD`` in the index and the working tree.
* A file ``HEAD`` doesn't hold (untracked, newly added, a rename's new name)
  is dropped from the index and its working copy goes to the Recycle Bin,
  never unlinked, so a wrong tap can still be undone.

Only paths the current ``git status`` lists are touched, so an ignored file
or a clean one is never reached however the request names it, and a file
that appeared after the panel was drawn is not swept up by "discard all":
the browser always sends the exact list the confirmation showed. Every path
is checked by :func:`safe_relative_path` before git or the disk sees it.
"""

from __future__ import annotations

import logging
import os
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence

from src.git_utils import run_git, run_git_proc
from src.session_view.files.git_changes import (
    STATUS_UNTRACKED,
    ChangedFile,
    list_changes,
    safe_relative_path,
)

logger = logging.getLogger(__name__)

#: Paths per ``git restore`` / ``git rm`` call: keeps one command line well
#: under Windows' 32K-character limit for a discard of hundreds of files.
_PATHS_PER_CALL = 100

#: A restore of many files rewrites the working tree, which can take longer
#: than the runner's default few seconds on a large repo.
_WRITE_TIMEOUT_S = 60.0

#: How a Git older than 2.23 answers ``restore``. Only this answer may fall
#: back: any other error is a real refusal that must not be retried.
_NO_RESTORE = "git: 'restore' is not a git command"


@dataclass
class DiscardResult:
    restored: List[str] = field(default_factory=list)
    recycled: List[str] = field(default_factory=list)
    skipped: List[str] = field(default_factory=list)
    failed: List[Dict[str, str]] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "ok": not self.failed,
            "restored": self.restored,
            "recycled": self.recycled,
            "skipped": self.skipped,
            "failed": self.failed,
        }


# ------------------------------------------------------------ recycle bin


def _recycle_windows(target: Path) -> None:
    """Send one file or folder to the Recycle Bin through the shell."""
    import ctypes
    from ctypes import wintypes

    class SHFILEOPSTRUCTW(ctypes.Structure):
        _fields_ = [
            ("hwnd", wintypes.HWND),
            ("wFunc", wintypes.UINT),
            ("pFrom", wintypes.LPCWSTR),
            ("pTo", wintypes.LPCWSTR),
            ("fFlags", ctypes.c_uint16),
            ("fAnyOperationsAborted", wintypes.BOOL),
            ("hNameMappings", ctypes.c_void_p),
            ("lpszProgressTitle", wintypes.LPCWSTR),
        ]

    fo_delete = 0x0003
    # Undo (the Recycle Bin), and no dialog of any kind: the webapp has no
    # desktop in front of it to answer one.
    flags = 0x0040 | 0x0010 | 0x0004 | 0x0400  # ALLOWUNDO | NOCONFIRMATION | SILENT | NOERRORUI
    op = SHFILEOPSTRUCTW()
    op.wFunc = fo_delete
    op.pFrom = str(target) + "\0"  # the API takes a double-NUL-terminated list
    op.fFlags = flags
    code = ctypes.windll.shell32.SHFileOperationW(ctypes.byref(op))
    if code != 0 or op.fAnyOperationsAborted:
        raise OSError(f"the Recycle Bin refused it (code {code:#x})")
    if os.path.lexists(target):
        raise OSError("still on disk after the Recycle Bin move")


def _recycle_macos(target: Path) -> None:
    """Move one file or folder into the user's Trash under a free name."""
    trash = Path.home() / ".Trash"
    if not trash.is_dir():
        raise OSError("no Trash folder on this host")
    dest = trash / target.name
    n = 1
    while os.path.lexists(dest):
        dest = trash / f"{target.stem} {n}{target.suffix}"
        n += 1
    # must-use-exempt: a move into the Trash, not an atomic write of new content
    os.replace(target, dest)


def recycle(target: Path) -> None:
    """Move ``target`` to the Recycle Bin (Trash on macOS); never unlink it.

    A host with neither raises ``OSError`` and the file stays where it is.
    """
    if os.name == "nt":
        _recycle_windows(target)
    elif sys.platform == "darwin":
        _recycle_macos(target)
    else:
        raise OSError("no Recycle Bin on this host")


# --------------------------------------------------------------- discard


def _chunks(items: Sequence[str]) -> List[List[str]]:
    return [list(items[i:i + _PATHS_PER_CALL]) for i in range(0, len(items), _PATHS_PER_CALL)]


def _git_write(project_dir: Path, args: List[str]) -> str:
    """Run a writing git command; ``""`` on success, else git's own error."""
    # --literal-pathspecs: a file named ``a*`` or ``[x]`` means that file only.
    proc = run_git_proc(project_dir, ["--literal-pathspecs", *args], timeout=_WRITE_TIMEOUT_S)
    if proc is None:
        return "git could not run"
    if proc.returncode != 0:
        return (proc.stderr or "").strip() or f"git exited {proc.returncode}"
    return ""


def _restore_to_head(project_dir: Path, paths: List[str]) -> str:
    """Put ``paths``, all held by ``HEAD``, back in the index and working tree."""
    error = _git_write(project_dir, ["restore", "--source=HEAD", "--staged", "--worktree", "--", *paths])
    if _NO_RESTORE not in error:
        return error
    logger.info("ℹ️ discard: this git has no restore, using checkout HEAD for %d file(s) in %s",
                len(paths), project_dir.name)
    return _git_write(project_dir, ["checkout", "HEAD", "--", *paths])


def _has_head(project_dir: Path) -> bool:
    return run_git(project_dir, ["rev-parse", "--verify", "--quiet", "HEAD"]) is not None


def _in_head(project_dir: Path, rel: str) -> bool:
    return run_git(project_dir, ["--literal-pathspecs", "cat-file", "-e", f"HEAD:{rel}"]) is not None


def _normalise(rel_path: str) -> str:
    """The form ``git status`` lists a path in: forward slashes, and a nested
    repository's trailing ``/`` dropped (it is recycled as a folder)."""
    return str(rel_path or "").strip().replace("\\", "/").rstrip("/")


def discard_changes(
    project_dir: Path,
    paths: Sequence[str],
    *,
    recycler: Optional[Callable[[Path], None]] = None,
) -> DiscardResult:
    """Throw away the changes of ``paths`` in ``project_dir``.

    Raises ``ValueError`` before touching anything when any path is not a
    clean relative path inside the project (absolute, ``..``, a symlink out).
    A path ``git status`` does not list as changed is returned in
    ``skipped``. A path git or the Recycle Bin refused is in ``failed`` with
    the reason; the rest are done.
    """
    project_dir = Path(project_dir)
    recycler = recycler or recycle
    wanted: List[str] = []
    for raw in paths:
        rel = _normalise(raw)
        safe_relative_path(project_dir, rel)
        if rel not in wanted:
            wanted.append(rel)

    current: Dict[str, ChangedFile] = {
        _normalise(f.path): f for f in list_changes(project_dir).files
    }
    head = _has_head(project_dir)
    result = DiscardResult()
    restore: List[str] = []    # paths HEAD holds: back to HEAD
    unstage: List[str] = []    # paths in the index HEAD lacks: out of the index
    remove: List[str] = []     # working copies HEAD lacks: to the Recycle Bin
    for rel in wanted:
        changed = current.get(rel)
        if changed is None:
            result.skipped.append(rel)
            continue
        if changed.status == STATUS_UNTRACKED:
            remove.append(rel)
            continue
        if changed.old_path:
            old = _normalise(changed.old_path)
            if head and _in_head(project_dir, old) and old not in restore:
                restore.append(old)
        if head and _in_head(project_dir, rel):
            restore.append(rel)
        else:
            unstage.append(rel)
            remove.append(rel)

    for chunk in _chunks(unstage):
        error = _git_write(project_dir, ["rm", "--cached", "--force", "--quiet", "--ignore-unmatch", "--", *chunk])
        if error:
            result.failed.extend({"path": p, "error": error} for p in chunk)
            remove = [p for p in remove if p not in chunk]
    for chunk in _chunks(restore):
        error = _restore_to_head(project_dir, chunk)
        if error:
            result.failed.extend({"path": p, "error": error} for p in chunk)
        else:
            result.restored.extend(chunk)
    for rel in remove:
        target = project_dir / Path(*rel.split("/"))   # the link itself, never what it points at
        if not os.path.lexists(target):
            result.recycled.append(rel)   # a staged add already gone from disk
            continue
        try:
            recycler(target)
        except OSError as exc:
            result.failed.append({"path": rel, "error": str(exc)})
            continue
        result.recycled.append(rel)

    if result.restored:
        logger.info("↩️ discard: restored %d file(s) to HEAD in %s: %s",
                    len(result.restored), project_dir.name, ", ".join(result.restored))
    if result.recycled:
        logger.info("🗑️ discard: moved %d file(s) to the Recycle Bin from %s: %s",
                    len(result.recycled), project_dir.name, ", ".join(result.recycled))
    if result.failed:
        logger.warning("⚠️ discard: %d file(s) not discarded in %s: %s",
                       len(result.failed), project_dir.name,
                       "; ".join(f"{f['path']}: {f['error']}" for f in result.failed))
    return result

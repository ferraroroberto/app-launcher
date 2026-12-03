"""What one leftover worktree holds, and whether it changed since it was shown.

Every field is ``None`` when git could not say, so an unreadable tree never
reads as an empty one. ``mark`` fingerprints HEAD, the branch, the status list
and each changed file's size and time: the owner's Keep lasts while it is the
same, and Remove refuses a tree whose mark moved under the confirmation.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import List, Optional

from src.git_utils import resolve_default_ref, run_git, run_git_proc

# A status walk over a large tree outlasts the default budget on a loaded box.
_TIMEOUT = 30.0


@dataclass(frozen=True)
class Facts:
    branch: Optional[str] = None  # "" is a detached HEAD
    files: Optional[int] = None
    unpushed: Optional[int] = None  # commits no remote ref holds
    ahead: Optional[int] = None  # commits beyond the default branch
    last_touched: Optional[str] = None
    mark: Optional[str] = None


def _count(path: Path, *args: str) -> Optional[int]:
    out = run_git(path, ["rev-list", "--count", *args], timeout=_TIMEOUT)
    return int(out) if out and out.isdigit() else None


def _changed_paths(path: Path) -> Optional[List[str]]:
    result = run_git_proc(
        path, ["status", "--porcelain", "-z", "--untracked-files=all"], timeout=_TIMEOUT)
    if result is None or result.returncode != 0:
        return None
    records = iter(result.stdout.split("\0"))
    entries: List[str] = []
    for record in records:
        if not record:
            continue
        entries.append(record)
        if record[0] in "RC":  # the old name follows as its own record
            next(records, None)
    return entries


def read_facts(path: Path) -> Facts:
    """The facts of the linked worktree at ``path``."""
    path = Path(path)
    # Without its own .git, git would answer for a parent repository.
    if not (path / ".git").exists():
        return Facts()
    branch = run_git(path, ["branch", "--show-current"], timeout=_TIMEOUT)
    head = run_git(path, ["rev-parse", "HEAD"], timeout=_TIMEOUT)
    entries = _changed_paths(path)
    ref = resolve_default_ref(path, fallback_refs=("origin/main", "origin/master"), timeout=_TIMEOUT)

    stamps: List[float] = []
    seen: List[str] = []
    readable = True
    for entry in entries or []:
        try:
            stat = (path / entry[3:]).lstat()
        except FileNotFoundError:
            seen.append(f"{entry}:gone")
            continue
        except OSError:
            readable = False
            continue
        stamps.append(stat.st_mtime)
        seen.append(f"{entry}:{stat.st_size}:{stat.st_mtime_ns}")
    committed = run_git(path, ["log", "-1", "--format=%ct", "HEAD"], timeout=_TIMEOUT)
    if committed and committed.isdigit():
        stamps.append(float(committed))

    mark = None
    if readable and entries is not None and head and branch is not None:
        mark = hashlib.sha256("\0".join([head, branch, *seen]).encode("utf-8", "replace")).hexdigest()[:16]
    return Facts(
        branch=branch,
        files=None if entries is None else len(entries),
        unpushed=_count(path, "HEAD", "--not", "--remotes"),
        ahead=_count(path, f"{ref}..HEAD") if ref else None,
        last_touched=(
            datetime.fromtimestamp(max(stamps), timezone.utc).isoformat(timespec="seconds")
            if stamps else None
        ),
        mark=mark,
    )

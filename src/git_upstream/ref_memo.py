"""A git answer kept until the files it was read from change.

The git-status poll asks each repo the same ref questions every ~45 s (which
branch is the default, is there an ``origin``, how far is the default branch
from ``origin/<default>``). Those answers move only when a ref, the packed-ref
file or the config is written, so :func:`memoized` keeps one and re-spawns git
only after a fingerprint of those files differs.

The working tree is deliberately not part of any fingerprint: an edit to a
tracked file or a new untracked file touches no file under ``.git`` that this
looks at, so the dirty flag keeps being read from ``git status`` on every scan.
"""

from __future__ import annotations

import os
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, Optional, Tuple, TypeVar

T = TypeVar("T")

# A file git wrote within this window can be rewritten in the same filesystem
# timestamp tick, which an mtime compare cannot see (git's "racy" index rule).
# A fingerprint that young is not trusted, so the answer is read fresh.
_RACY_NS = 2_000_000_000

_lock = threading.Lock()
_memo: Dict[Tuple[str, str], Tuple[Tuple[Any, ...], Any]] = {}


def _git_dirs(project_dir: Path) -> Optional[Tuple[Path, Path]]:
    """``(git dir, common dir)`` of a checkout, or ``None`` when unreadable.

    A linked worktree's ``.git`` is a file naming its own git dir, whose
    ``commondir`` file points at the repo that owns the refs and the config.
    """
    dot_git = Path(project_dir) / ".git"
    try:
        if dot_git.is_dir():
            return dot_git, dot_git
        text = dot_git.read_text(encoding="utf-8").strip()
    except OSError:
        return None
    if not text.startswith("gitdir:"):
        return None
    git_dir = Path(text[len("gitdir:"):].strip())
    if not git_dir.is_absolute():
        git_dir = Path(project_dir) / git_dir
    try:
        common = (git_dir / "commondir").read_text(encoding="utf-8").strip()
    except OSError:
        return git_dir, git_dir
    common_dir = Path(common)
    if not common_dir.is_absolute():
        common_dir = git_dir / common_dir
    return git_dir, common_dir


def _tree_dir_mtimes(root: Path) -> Optional[Tuple[int, ...]]:
    """mtimes of ``root`` and every directory under it, in a stable order.

    Git writes a ref through a lock file renamed into place, so a ref being
    created, moved or deleted changes its parent directory's mtime.
    """
    out = []
    stack = [root]
    try:
        while stack:
            current = stack.pop()
            out.append(current.stat().st_mtime_ns)
            with os.scandir(current) as it:
                subdirs = sorted(e.path for e in it if e.is_dir(follow_symlinks=False))
            stack.extend(Path(p) for p in subdirs)
    except FileNotFoundError:
        return (0,) if not out else None
    except OSError:
        return None
    return tuple(out)


def _file_mtime(path: Path) -> Optional[int]:
    try:
        return path.stat().st_mtime_ns
    except FileNotFoundError:
        return 0
    except OSError:
        return None


def ref_fingerprint(project_dir: Path) -> Optional[Tuple[Any, ...]]:
    """What the ref-derived answers were read from, or ``None`` to not trust a cache.

    ``None`` for a path that is not a plain git checkout, any unreadable file,
    and a file written within the last two seconds.
    """
    dirs = _git_dirs(project_dir)
    if dirs is None:
        return None
    _git_dir, common = dirs
    heads = _tree_dir_mtimes(common / "refs" / "heads")
    origin = _tree_dir_mtimes(common / "refs" / "remotes" / "origin")
    config = _file_mtime(common / "config")
    packed = _file_mtime(common / "packed-refs")
    if heads is None or origin is None or config is None or packed is None:
        return None
    stamps = (*heads, *origin, config, packed)
    if time.time_ns() - max(stamps) < _RACY_NS:
        return None
    return (heads, origin, config, packed)


def memoized(
    project_dir: Path,
    name: str,
    compute: Callable[[], Optional[T]],
    *,
    ref: str = "",
) -> Optional[T]:
    """``compute()`` once per state of the repo's refs and config.

    ``name`` (with ``ref`` for an answer that depends on a branch) keys the
    answer. A ``None`` result is never kept: git returns it for a timeout as
    well as for "no such ref", and a kept timeout would read as a fact until
    the next ref write.
    """
    fingerprint = ref_fingerprint(project_dir)
    if fingerprint is None:
        return compute()
    key = (str(Path(project_dir).resolve()).lower(), f"{name}:{ref}")
    with _lock:
        hit = _memo.get(key)
    if hit is not None and hit[0] == fingerprint:
        return hit[1]
    value = compute()
    if value is not None:
        with _lock:
            _memo[key] = (fingerprint, value)
    return value


def forget_all() -> None:
    """Drop every kept answer (a test's clean slate)."""
    with _lock:
        _memo.clear()

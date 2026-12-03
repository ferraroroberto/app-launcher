"""Files a chat reply names, looked at from the Chat pane's file chip.

A reply that names a file (``report.html``, ``C:/tmp/out.png``,
``src/app.py:12``) gets a chip there, and the chip's menu opens or downloads
that file. This module decides which of those files the launcher may show,
and reads them. Read-only: nothing here writes, renames or deletes.

**Roots.** A file is shown only from under one of:

* the session's own folder (its ``project_dir``);
* a worktree of it: a sibling folder named ``<project>-wt-<N>``, where a
  session's agent builds when the primary checkout is busy;
* the outbox's declared scratch roots (``outbox_scratch_roots``);
* the machine's top-level temp folder (:func:`machine_tmp_root`).

The guards are the outbox's (:func:`src.session_view.outbox.locate_source`
and :func:`~src.session_view.outbox.read_source`): the path is fully
resolved, ``..``, symlinks and junctions included, before it is compared
with the roots by path components, and a network or device path is refused
before any filesystem call. A worktree root is taken from the already
resolved path, never resolved again, so a worktree folder that is itself a
junction cannot carry the root somewhere else.

**Secret files** are refused by name (:func:`is_secret_name`), whatever
root they sit under. app-launcher-lite refuses the same names: change the
two together.

:func:`probe` answers from a stat alone and never reads a byte, so the chips
of a long reply cost no file reads; :func:`read` reads only on a tap.

Webapp-only: not on the session-host import closure.
"""

from __future__ import annotations

import logging
import os
import re
import sys
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

from src.session_view import outbox

logger = logging.getLogger(__name__)

# The most paths one probe request may ask about: a long reply's chips are
# asked for in batches of this size.
MAX_PROBE_PATHS = 64
MAX_PATH_CHARS = 1024

# A "credentials" name is a secret only as a data file: source code that
# handles credentials stays readable.
_CREDENTIAL_SUFFIXES = ("", ".csv", ".ini", ".json", ".toml", ".txt", ".xml", ".yaml", ".yml")


def is_secret_name(name: str) -> bool:
    """Is ``name`` a secret-bearing file's: ``.env*``, ``*.key``, ``*.pem``,
    or a credentials file?"""
    low = name.lower()
    stem, suffix = os.path.splitext(low)
    return (
        low.startswith(".env")
        or suffix in (".key", ".pem")
        or ("credentials" in stem and suffix in _CREDENTIAL_SUFFIXES)
    )


def _refuse_secret(resolved: Path) -> None:
    """Judged on the resolved name, so a link or an alternate spelling of a
    secret file is still that file."""
    if is_secret_name(resolved.name):
        raise outbox.OutboxRefusal("secret_file", "secret files (keys, .env, credentials) are not opened here")


def machine_tmp_root() -> str:
    """The machine's top-level temp folder, as a root the outbox resolves:
    ``<system drive>\\tmp`` on Windows, ``/tmp`` elsewhere. The owner keeps
    reports there, outside every project."""
    if sys.platform == "win32":
        return "%SystemDrive%/tmp"
    return "/tmp"


def roots_for(project_dir: Optional[str], scratch_roots: Iterable[str]) -> List[Path]:
    """The resolved roots every chip may read from (no worktree: that one
    depends on the path asked about, :func:`_worktree_root`)."""
    return outbox.allowed_roots(project_dir, [*scratch_roots, machine_tmp_root()])


def _worktree_root(candidate: Path, project_dir: Optional[str]) -> Optional[Path]:
    """The worktree folder ``candidate`` sits in, when that folder is a
    ``<project>-wt-<N>`` sibling of the session's folder, else None.
    ``candidate`` is resolved here, so the answer is a real folder on the
    path as it resolves now; the caller's own resolve is what is checked."""
    if not project_dir or outbox._is_network_or_device(str(candidate)):
        return None
    try:
        project = Path(project_dir).resolve(strict=True)
        resolved = candidate.resolve(strict=True)
        rel = resolved.relative_to(project.parent)
    except (OSError, RuntimeError, ValueError):
        return None
    if len(rel.parts) < 2:
        return None
    pattern = re.compile(re.escape(project.name) + r"-wt-\d+", re.IGNORECASE)
    if not pattern.fullmatch(rel.parts[0]):
        return None
    return project.parent / rel.parts[0]


def _candidate(path: str, project_dir: Optional[str]) -> Path:
    candidate = Path(str(path or "").strip())
    if not candidate.is_absolute() and project_dir:
        candidate = Path(project_dir) / candidate
    return candidate


def _roots_with_worktree(path: str, project_dir: Optional[str], roots: List[Path]) -> List[Path]:
    tree = _worktree_root(_candidate(path, project_dir), project_dir)
    return [*roots, tree] if tree is not None else roots


def probe(path: str, project_dir: Optional[str], roots: List[Path]) -> Dict[str, Any]:
    """What a chip for ``path`` may do: ``ok`` with the file's ``name``,
    ``kind``, ``size`` and resolved ``path``, or not ``ok`` with the
    outbox's ``reason`` and ``message``. A stat only, never a read."""
    text = str(path or "")
    if not text.strip() or len(text) > MAX_PATH_CHARS:
        return {"ok": False, "reason": "bad_request", "message": "not a path"}
    try:
        resolved, kind, size = outbox.locate_source(
            text, project_dir, _roots_with_worktree(text, project_dir, roots),
            any_text=True, check=_refuse_secret,
        )
    except outbox.OutboxRefusal as exc:
        return {"ok": False, "reason": exc.reason, "message": exc.message}
    return {"ok": True, "path": str(resolved), "name": resolved.name, "kind": kind, "size": size}


def read(path: str, project_dir: Optional[str], roots: List[Path]) -> Tuple[Path, bytes, str, str]:
    """``(resolved path, bytes, kind, media type)`` for ``path``, through the
    outbox's guards with a text fallback for unlisted extensions, else
    raises :class:`~src.session_view.outbox.OutboxRefusal`."""
    if len(str(path or "")) > MAX_PATH_CHARS:
        raise outbox.OutboxRefusal("bad_request", "not a path")
    return outbox.read_source(
        path, project_dir, _roots_with_worktree(path, project_dir, roots),
        any_text=True, check=_refuse_secret,
    )


def probe_many(paths: List[str], project_dir: Optional[str], scratch_roots: Iterable[str]) -> Dict[str, Dict[str, Any]]:
    """:func:`probe` for each of ``paths``, keyed by the path as asked."""
    roots = roots_for(project_dir, scratch_roots)
    found = {p: probe(p, project_dir, roots) for p in paths}
    logger.info(
        "ℹ️ file peek probe: %d paths, %d shown, roots=%d",
        len(found), sum(1 for f in found.values() if f["ok"]), len(roots),
    )
    return found

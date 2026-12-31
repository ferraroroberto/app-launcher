"""Files a chat reply names, looked at from the Chat pane's file chip.

A reply that names a file (``report.html``, ``C:/tmp/out.png``,
``src/app.py:12``) gets a chip there, and the chip's menu opens or downloads
that file; a chip naming a folder opens the folder view
(:mod:`src.session_view.files.folder_view`). This module decides which of those
paths the launcher may show, and reads a chip's file. Read-only: nothing here
writes, renames or deletes.

**Roots.** A file is shown only from under one of:

* the session's own folder (its ``project_dir``);
* a worktree of it: a sibling folder named ``<project>-wt-<N>``, where a
  session's agent builds when the primary checkout is busy;
* the outbox's declared scratch roots (``outbox_scratch_roots``);
* the machine's top-level temp folder (:func:`machine_tmp_root`).

With the owner's ``outbox_allow_any_local_path`` setting on
(:class:`~src.session_view.files.outbox.Roots`), any file on a local drive is in
reach too, but for the fixed list in :mod:`src.session_view.files.protected_paths`.

The guards are the outbox's (:func:`src.session_view.files.outbox.locate_source`
and :func:`~src.session_view.files.outbox.read_source`): the path is fully
resolved, ``..``, symlinks and junctions included, before it is compared
with the roots by path components, and a network or device path is refused
before any filesystem call. A worktree root is taken from the already
resolved path, never resolved again, so a worktree folder that is itself a
junction cannot carry the root somewhere else.

**Hidden paths** are refused (:func:`is_hidden_path`): a hidden name
anywhere below the root, or a file a repo declares secret. The chips and the
folder view ask the same function, so they give one answer for one file.
app-launcher-lite has the counterpart rule: change the two together.

:func:`probe` never reads a byte of the file asked about (it stats it, and
reads only the ``.fleet.toml`` declarations above it, once per request);
:func:`read` reads the file only on a tap.

Webapp-only: not on the session-host import closure.
"""

from __future__ import annotations

import fnmatch
import logging
import os
import re
import sys
from functools import partial
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

from src.installer_declaration import read_fleet_toml
from src.session_view.files import outbox
from src.session_view.files.protected_paths import CREDENTIAL_SUFFIXES, is_secret_name

logger = logging.getLogger(__name__)

# The most paths one probe request may ask about: a long reply's chips are
# asked for in batches of this size.
MAX_PROBE_PATHS = 64
MAX_PATH_CHARS = 1024

_SECRET_MESSAGE = "secret files (keys, .env, credentials, config) are not opened here"

# The names the fleet's secret scan presumes hold live values (fleet-config
# `hooks/secret_scan/read_sink.py`), hidden as well as :func:`is_secret_name`'s.
_SCAN_SAMPLE_MARKERS = (".sample", ".example", ".template", ".dist")
_SCAN_NAME_GLOBS = ("*secret*", "*token*.json", "*credential*.json") + tuple(
    f"*config*.{ext}" for ext in ("json", "yaml", "yml", "toml", "ini")
)


def is_hidden_name(name: str) -> bool:
    """Is ``name`` one never listed or served?"""
    if is_secret_name(name):
        return True
    low = name.lower()
    if any(marker in low for marker in _SCAN_SAMPLE_MARKERS):
        return False
    stem, suffix = os.path.splitext(low)
    if "password" in stem and suffix in CREDENTIAL_SUFFIXES:
        return True
    return any(fnmatch.fnmatchcase(low, pattern) for pattern in _SCAN_NAME_GLOBS)


def _own_declared_secrets(folder: Path) -> List[str]:
    """The paths ``folder``'s own ``.fleet.toml`` declares secret
    (``[install.migrate] secrets``), as normcased absolute paths. A file that
    is there and can't be read leaves them unknown, which refuses."""
    if not (folder / ".fleet.toml").is_file():
        return []
    try:
        install = read_fleet_toml(folder).get("install", {})
        listed = install.get("migrate", {}).get("secrets", [])
        if not isinstance(listed, list) or not all(isinstance(item, str) and item for item in listed):
            raise ValueError("secrets is not a list of paths")
    except (ValueError, AttributeError):
        raise outbox.OutboxRefusal(
            "secret_file", "a .fleet.toml here can’t be read, so its secret files are unknown"
        ) from None
    return [os.path.normcase(os.path.normpath(folder / item)) for item in listed]


def _declared_secrets(folder: Path, seen: Dict[Path, List[str]]) -> List[str]:
    """Every declared secret from ``folder`` and the folders above it,
    remembered in ``seen`` so one request reads each ``.fleet.toml`` once."""
    if folder not in seen:
        above = [] if folder.parent == folder else _declared_secrets(folder.parent, seen)
        seen[folder] = above + _own_declared_secrets(folder)
    return seen[folder]


def is_hidden_path(resolved: Path, roots: List[Path], seen: Dict[Path, List[str]]) -> bool:
    """Is any part of ``resolved`` below its root a hidden name, or is it (or a
    backup of it) declared secret by a repo holding it? Names are judged below
    the deepest root, so the root's own folder name never hides everything in
    it, and below the drive for a path only the "anywhere" setting reaches.
    ``seen`` is :func:`_declared_secrets`'s memory."""
    holding = [root for root in roots if outbox.is_inside(resolved, root)]
    if isinstance(roots, outbox.Roots) and roots.anywhere:
        if roots.never_opened(resolved) is not None:
            return True
        if not holding and outbox.on_local_drive(resolved):
            holding = [Path(resolved.anchor)]
    if not holding:
        return True
    root = max(holding, key=lambda r: len(r.parts))
    if any(is_hidden_name(part) for part in resolved.parts[len(root.parts):]):
        return True
    target = os.path.normcase(str(resolved))
    return any(
        target == secret or target.startswith((secret + os.sep, secret + "."))
        for secret in _declared_secrets(resolved.parent, seen)
    )


def _refuse_hidden(roots: List[Path], seen: Dict[Path, List[str]], resolved: Path) -> None:
    """Judged on the resolved path, so a link or an alternate spelling of a
    hidden file is still that file."""
    if is_hidden_path(resolved, roots, seen):
        raise outbox.OutboxRefusal("secret_file", _SECRET_MESSAGE)


def resolve_for_folder_view(path: str, project_dir: Optional[str], roots: List[Path]) -> Path:
    """The file or folder ``path`` names, when the folder view may touch it:
    the chips' roots, the outbox's path guards, and nothing hidden on the way
    down. Raises :class:`~src.session_view.files.outbox.OutboxRefusal`."""
    if len(str(path or "")) > MAX_PATH_CHARS:
        raise outbox.OutboxRefusal("bad_request", "not a path")
    reach = roots_with_worktree(path, project_dir, roots)
    resolved = outbox.resolve_inside(path, project_dir, reach)
    _refuse_hidden(reach, {}, resolved)
    return resolved


def locate_folder(path: str, project_dir: Optional[str], roots: List[Path]) -> Path:
    """:func:`resolve_for_folder_view`, refusing anything but a folder."""
    resolved = resolve_for_folder_view(path, project_dir, roots)
    if not resolved.is_dir():
        raise outbox.OutboxRefusal("not_a_folder", "the path is not a folder")
    return resolved


def machine_tmp_root() -> str:
    """The machine's top-level temp folder, as a root the outbox resolves:
    ``<system drive>\\tmp`` on Windows, ``/tmp`` elsewhere. The owner keeps
    reports there, outside every project."""
    if sys.platform == "win32":
        return "%SystemDrive%/tmp"
    # security-exempt: a root the outbox reads the owner's reports from; nothing is created there
    return "/tmp"


def roots_for(
    project_dir: Optional[str], scratch_roots: Iterable[str], *,
    anywhere: bool = False, keep_closed: Iterable[str] = (),
) -> outbox.Roots:
    """The resolved roots every chip may read from (no worktree: that one
    depends on the path asked about, :func:`_worktree_root`)."""
    return outbox.allowed_roots(
        project_dir, [*scratch_roots, machine_tmp_root()], anywhere=anywhere, keep_closed=keep_closed,
    )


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
    # The worktree folder itself counts (its chip opens the folder view); a
    # plain file beside the project that merely carries the name does not.
    if not rel.parts or (len(rel.parts) == 1 and not resolved.is_dir()):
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


def roots_with_worktree(path: str, project_dir: Optional[str], roots: List[Path]) -> List[Path]:
    """``roots`` plus the worktree ``path`` sits in, when it sits in one."""
    tree = _worktree_root(_candidate(path, project_dir), project_dir)
    if tree is None:
        return roots
    return roots.plus(tree) if isinstance(roots, outbox.Roots) else [*roots, tree]


def probe(
    path: str, project_dir: Optional[str], roots: List[Path], seen: Optional[Dict[Path, List[str]]] = None,
) -> Dict[str, Any]:
    """What a chip for ``path`` may do: ``ok`` with the file's ``name``,
    ``kind``, ``size`` and resolved ``path`` (``kind`` ``folder`` for a folder
    the folder view may list), or not ``ok`` with the outbox's ``reason`` and
    ``message``. The file itself is never read. ``seen`` is
    :func:`_declared_secrets`'s memory, shared across one request."""
    text = str(path or "")
    if not text.strip() or len(text) > MAX_PATH_CHARS:
        return {"ok": False, "reason": "bad_request", "message": "not a path"}
    reach = roots_with_worktree(text, project_dir, roots)
    try:
        resolved, kind, size = outbox.locate_source(
            text, project_dir, reach,
            any_text=True, check=partial(_refuse_hidden, reach, {} if seen is None else seen),
        )
    except outbox.OutboxRefusal as exc:
        if exc.reason == "not_a_file":
            return _probe_folder(text, project_dir, roots)
        # security-exempt: the refusal's own authored sentence, never another exception's text
        return {"ok": False, "reason": exc.reason, "message": exc.message}
    return {"ok": True, "path": str(resolved), "name": resolved.name, "kind": kind, "size": size}


def _probe_folder(path: str, project_dir: Optional[str], roots: List[Path]) -> Dict[str, Any]:
    try:
        folder = locate_folder(path, project_dir, roots)
    except outbox.OutboxRefusal as exc:
        # security-exempt: the refusal's own authored sentence, never another exception's text
        return {"ok": False, "reason": exc.reason, "message": exc.message}
    return {"ok": True, "path": str(folder), "name": folder.name or str(folder), "kind": "folder", "size": 0}


def read(path: str, project_dir: Optional[str], roots: List[Path]) -> Tuple[Path, bytes, str, str]:
    """``(resolved path, bytes, kind, media type)`` for ``path``, through the
    outbox's guards with a text fallback for unlisted extensions, else
    raises :class:`~src.session_view.files.outbox.OutboxRefusal`."""
    if len(str(path or "")) > MAX_PATH_CHARS:
        raise outbox.OutboxRefusal("bad_request", "not a path")
    reach = roots_with_worktree(path, project_dir, roots)
    return outbox.read_source(path, project_dir, reach, any_text=True, check=partial(_refuse_hidden, reach, {}))


def probe_many(
    paths: List[str], project_dir: Optional[str], scratch_roots: Iterable[str], *,
    anywhere: bool = False, keep_closed: Iterable[str] = (),
) -> Dict[str, Dict[str, Any]]:
    """:func:`probe` for each of ``paths``, keyed by the path as asked."""
    roots = roots_for(project_dir, scratch_roots, anywhere=anywhere, keep_closed=keep_closed)
    seen: Dict[Path, List[str]] = {}
    found = {p: probe(p, project_dir, roots, seen) for p in paths}
    logger.info(
        "ℹ️ file peek probe: %d paths, %d shown, roots=%d, anywhere=%s",
        len(found), sum(1 for f in found.values() if f["ok"]), len(roots), anywhere,
    )
    return found

"""The Chat pane's folder view: list a folder a reply names, read a small file
in it. Read-only: nothing here writes, renames or deletes, and nothing is
polled: a folder is read when it is opened.

Which paths are in reach is :mod:`src.session_view.files.file_peek`'s answer (the
chips' roots, the outbox's path guards, hidden names). On top of that:

* an entry whose resolved target leaves the roots, or passes through a hidden
  name, is left out of a listing, so a link or junction shows nothing the
  folder view could not open, and so is a file a repo declares secret;
* a file is viewable only when its extension is on the lists below and it is
  within that kind's cap; a text file's bytes must then prove UTF-8 text with
  no credential in it (:data:`_CREDENTIAL_RE`).

Webapp-only: not on the session-host import closure.
"""

from __future__ import annotations

import logging
import os
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from src.session_view.files import file_peek, outbox

logger = logging.getLogger(__name__)

# A listing longer than this is cut, and says so.
MAX_ENTRIES = 500
# Text, Markdown and code are read into one listing on a phone.
MAX_TEXT_BYTES = 1024 * 1024
# A self-contained HTML report carries its images inline, so it gets more.
MAX_HTML_BYTES = 5 * 1024 * 1024

_TEXT_SUFFIXES = frozenset(
    ".txt .log .json .jsonl .toml .yaml .yml .csv .tsv .ini .cfg .xml .py .js .mjs .cjs .ts .tsx .jsx"
    " .css .sh .bash .ps1 .psm1 .bat .cmd .sql .rs .go .java .kt .swift .c .h .cpp .hpp .cs .rb .php"
    " .lua .mmd .diff .patch .rst".split()
)
_TEXT_KINDS = ("text", "markdown", "html")

# The credential shapes the fleet's secret scan blocks (fleet-config
# `hooks/_lib.py` SECRET_PATTERNS): Slack, Telegram bot, `sk-` API key,
# GitHub token, AWS access key id.
_CREDENTIAL_RE = re.compile(
    r"\bxox[baprs]-[A-Za-z0-9]+-[A-Za-z0-9]+-[A-Za-z0-9]{8,}"
    r"|\b\d{8,10}:[A-Za-z0-9_-]{35}\b"
    r"|\bsk-[A-Za-z0-9_-]{20,}"
    r"|\bgh[pousr]_[A-Za-z0-9_]{20,}"
    r"|\bAKIA[0-9A-Z]{16}"
)


def view_kind(name: str) -> Optional[str]:
    """The kind the folder view opens a file called ``name`` as, else None.
    Archives are download-only elsewhere and are not viewable here."""
    kind = outbox.kind_of(name)
    if kind is not None:
        return None if kind == "archive" else kind
    return "text" if Path(name).suffix.lower() in _TEXT_SUFFIXES else None


def view_limit(kind: str) -> int:
    """The most bytes the folder view opens for a file of ``kind``."""
    if kind == "html":
        return MAX_HTML_BYTES
    return MAX_TEXT_BYTES if kind in _TEXT_KINDS else outbox.MAX_FILE_BYTES


def _limit_label(limit: int) -> str:
    return f"{limit // (1024 * 1024)} MB"


def _entry(
    folder: Path, name: str, is_dir: bool, reach: List[Path], seen: Dict[Path, List[str]],
) -> Optional[Dict[str, Any]]:
    """One listing row, or None when the entry may not be shown."""
    path = folder / name
    try:
        target = path.resolve(strict=True)
        stat = target.stat()
    except (OSError, RuntimeError):
        return None
    if file_peek.is_hidden_path(target, reach, seen):
        return None
    row: Dict[str, Any] = {
        "name": name, "path": str(path), "type": "folder" if is_dir else "file",
        "size": None, "modified": stat.st_mtime, "kind": None, "viewable": False, "reason": None,
    }
    if is_dir:
        return row
    kind = view_kind(target.name)
    row.update(size=stat.st_size, kind=kind)
    if kind is None:
        row["reason"] = "this file type can’t be viewed"
    elif stat.st_size > view_limit(kind):
        row["reason"] = f"over the {_limit_label(view_limit(kind))} view limit"
    else:
        row["viewable"] = True
    return row


def list_folder(path: str, project_dir: Optional[str], roots: List[Path]) -> Dict[str, Any]:
    """The folder ``path`` names: its resolved ``path`` and ``name``, its
    ``entries`` (folders first, then files, by name), how many were ``hidden``
    and how many fell past :data:`MAX_ENTRIES` (``more``). Raises
    :class:`~src.session_view.files.outbox.OutboxRefusal`."""
    folder = file_peek.locate_folder(path, project_dir, roots)
    # A worktree root belongs to the path asked about, so entries are judged
    # against the same roots as the folder itself.
    reach = file_peek.roots_with_worktree(str(folder), project_dir, roots)
    try:
        with os.scandir(folder) as found:
            names = [(e.name, e.is_dir()) for e in found]
    except OSError:
        raise outbox.OutboxRefusal("not_found", "the folder could not be read") from None
    shown = [n for n in names if not file_peek.is_hidden_name(n[0])]
    hidden = len(names) - len(shown)
    shown.sort(key=lambda n: (not n[1], n[0].lower(), n[0]))
    entries: List[Dict[str, Any]] = []
    seen: Dict[Path, List[str]] = {}
    more = 0
    for index, (name, is_dir) in enumerate(shown):
        if len(entries) >= MAX_ENTRIES:
            more = len(shown) - index
            break
        row = _entry(folder, name, is_dir, reach, seen)
        if row is None:
            hidden += 1
        else:
            entries.append(row)
    logger.info("ℹ️ folder view listed: %d entries, %d hidden, %d past the cap", len(entries), hidden, more)
    return {"path": str(folder), "name": folder.name or str(folder), "entries": entries,
            "hidden": hidden, "more": more}


def read_file(path: str, project_dir: Optional[str], roots: List[Path]) -> Tuple[Path, bytes, str, str]:
    """``(resolved path, bytes, kind, media type)`` of a file the folder view
    may show, else raises :class:`~src.session_view.files.outbox.OutboxRefusal`."""
    resolved = file_peek.resolve_for_folder_view(path, project_dir, roots)
    if not resolved.is_file():
        raise outbox.OutboxRefusal("not_a_file", "the path is not a regular file")
    kind = view_kind(resolved.name)
    if kind is None:
        raise outbox.OutboxRefusal("type_not_allowed", "this file type can’t be viewed")
    limit = view_limit(kind)
    try:
        with resolved.open("rb") as fh:
            data = fh.read(limit + 1)
    except OSError:
        raise outbox.OutboxRefusal("not_found", "the file could not be read") from None
    if len(data) > limit:
        raise outbox.OutboxRefusal("too_large", f"the file is over the {_limit_label(limit)} view limit")
    media = outbox.sniff_media(kind, data, resolved.suffix)
    if media is None:
        message = "the file is binary, not text" if kind in _TEXT_KINDS else f"the file is not a valid {kind} file"
        raise outbox.OutboxRefusal("content_mismatch", message)
    if kind in _TEXT_KINDS and _CREDENTIAL_RE.search(data.decode("utf-8")):
        raise outbox.OutboxRefusal("secret_file", "the file looks like it holds a credential, so it is not shown")
    return resolved, data, kind, media

"""Changed files of one agent session, folded from its transcript.

The session's ⋮ → *Changed files* lists every file its edit steps created,
modified or (best effort) deleted, with +/- counts, and opens each file into
the diffs of its own edits, in order. Deliberately built from the transcript
alone, never ``git diff``: the working tree mixes this session's edits with
other work in the same folder, and shows nothing once the work is committed
or the worktree is gone — the transcript is the durable record that still
holds after both.

Two folds share one output. **Claude** records its own diff after each
successful edit (``toolUseResult``, read by :func:`claude.recorded_edit` — the
same reading a Chat step takes), so its fold prefilters raw lines for that
marker: measured at 0.1 s for a 111 MB transcript on the dev box. **Every
other agent** records only the call and its result, so its fold runs the
flavour's own entry builder — the one Chat uses — and reads the ``edited`` /
``wrote`` / ``deleted`` steps it built, skipping any marked ``error``. Either
way the per-file totals are the sum of the per-step counts a Chat step shows,
by construction. Those diffs are worked out from the edit's own text, so most
carry no line numbers (:mod:`._shared`).

Bounded work per request: the Claude scan reads at most :data:`SCAN_CEILING`
bytes; the builder fold at most :data:`FLAVOR_SCAN_CEILING`, in windows of
:data:`FLAVOR_WINDOW` so memory stays flat. Both read the *newest* part of the
file and report ``partial`` with a ``next_cursor`` when they cut; passing it
back as ``before`` reads the next older window, so a long transcript is
paged back to its start. The per-file reads (a diff, the jail) take ``since``,
the oldest cursor the panel has loaded, so a file found in an older window
opens too. Measured on the dev box: the
largest Codex rollout, 33.8 MB, builds whole in 0.22 s (~6.5 ms/MB), so the
64 MiB ceiling is ~0.4 s at worst; no rollout there passes it.

The panel's File view is the one place this module touches a changed
file itself: :func:`changed_file_path` finds a requested file in the fold
(the jail), :func:`read_text_file` reads it, bounded, with a distinct refusal
per reason it can't be shown.
"""

from __future__ import annotations

import json
import posixpath
import re
from pathlib import Path, PureWindowsPath
from typing import Any, Dict, Iterator, List, NamedTuple, Optional, Set, Tuple

from src.session_view.reading.shell_changes import MAY_CHANGE_FILES, file_ops
from src.session_view.reading.transcript import FLAVORS
from src.transcript_flavors._shared import (
    DIFF_FULL_BYTES,
    Hunk,
    cap_diff,
    diff_counts,
    parse_line,
)
from src.transcript_flavors.claude import recorded_edit

SCAN_CEILING = 256 * 1024 * 1024
FLAVOR_SCAN_CEILING = 64 * 1024 * 1024
FLAVOR_WINDOW = 16 * 1024 * 1024
_EDIT_MARKER = b'"structuredPatch"'
_EDIT_VERBS = frozenset({"edited", "wrote", "deleted", "ran"})
_SHELL_CALL = re.compile(rb'"name":\s*"(?:Bash|PowerShell)"')
_MAY_CHANGE_FILES = re.compile(MAY_CHANGE_FILES.pattern.encode())

STATUS_ADDED = "A"
STATUS_MODIFIED = "M"
STATUS_DELETED = "D"
STATUS_RENAMED = "R"


class Edit(NamedTuple):
    """One successful edit step, whichever agent made it."""
    path: str
    hunks: List[Hunk]
    created: bool
    ts: Any
    deleted: bool = False
    added: int = 0
    removed: int = 0
    truncated: bool = False    # the recorded diff was already cut at DIFF_FULL_BYTES
    renamed_from: Optional[str] = None   # a shell move: the path it came from
    via: Optional[str] = None            # the shell command that did it ("rm", "git mv", ...)
    unsure: bool = False                 # a command that may have removed files it did not name


def _key(path: str) -> str:
    """Fold key for one file: Windows paths compare case-insensitively and
    either slash."""
    return path.replace("\\", "/").rstrip("/").lower()


def _line_start(path: Path, start: int) -> int:
    """The first line boundary at or after byte ``start``: ``start`` itself
    when it sits on one (the byte before is a newline), else the start of
    the next line, so a window that lands mid-line drops only that torn
    line's head — it belongs to the older window ending here."""
    if start <= 0:
        return 0
    with path.open("rb") as fh:
        fh.seek(start - 1)
        return start - 1 + len(fh.readline())


def _span(path: Path, ceiling: int, before: Optional[int], since: Optional[int]) -> Tuple[int, int]:
    """``(first, end)``: the bytes one request reads. ``end`` is ``before``
    (the ``next_cursor`` of the window after it) or the file's end; the start
    is ``since`` when the caller names it (every window the panel has loaded),
    else ``ceiling`` bytes back. ``first`` is the first whole line there, and
    — unless that line is past ``end`` — the cursor of the next older window."""
    size = path.stat().st_size
    end = size if before is None else max(0, min(before, size))
    start = max(0, min(since, end)) if since is not None else max(0, end - ceiling)
    first = _line_start(path, start)
    return (first if first < end else start), end


def _shell_edits(command: Any, ts: Any, project: Optional[str]) -> List[Edit]:
    """The removals and moves one shell command makes, as edits; a command
    that may also have touched files it did not name adds one ``unsure`` edit
    (no path) so the list can say so."""
    if not isinstance(command, str):
        return []
    ops, unsure = file_ops(command, project, lambda p: Path(p).is_dir())
    out = [
        Edit(op.src, [], False, ts, deleted=True, via=op.via) if op.dest is None
        else Edit(op.dest, [], False, ts, renamed_from=op.src, via=op.via)
        for op in ops
    ]
    if unsure:
        out.append(Edit("", [], False, ts, unsure=True))
    return out


def _claude_shell_call(raw: bytes, project: Optional[str]) -> Optional[Tuple[bytes, List[Edit]]]:
    """``(tool_use id, edits)`` for a Bash/PowerShell call line that may remove
    or move files, else None."""
    if not _SHELL_CALL.search(raw) or not _MAY_CHANGE_FILES.search(raw):
        return None
    obj = parse_line(raw.decode("utf-8", errors="replace"))
    content = (obj.get("message") or {}).get("content") if isinstance(obj, dict) else None
    for block in content if isinstance(content, list) else []:
        if isinstance(block, dict) and block.get("type") == "tool_use" and isinstance(block.get("id"), str):
            edits = _shell_edits((block.get("input") or {}).get("command"), obj.get("timestamp"), project)
            return (block["id"].encode("utf-8"), edits) if edits else None
    return None


def _claude_result_failed(raw: bytes) -> bool:
    """Whether a result line reports its call as failed."""
    obj = parse_line(raw.decode("utf-8", errors="replace"))
    content = (obj.get("message") or {}).get("content") if isinstance(obj, dict) else None
    return any(isinstance(b, dict) and b.get("type") == "tool_result" and b.get("is_error")
               for b in content or []) if isinstance(content, list) else False


def _claude_edits(path: Path, needle: Optional[bytes] = None, before: Optional[int] = None,
                  since: Optional[int] = None, project: Optional[str] = None) -> Tuple[Iterator[Edit], int]:
    """``(edits, offset)``: every successful recorded edit in file order from
    ``offset`` on (at most :data:`SCAN_CEILING` bytes ending at ``before``, or
    from ``since``); a non-zero ``offset`` means older lines were not read.
    ``needle`` pre-filters raw lines before parsing (one file's diff); it
    never applies to a shell command, which may name its file relatively.
    A file-moving shell call is held until its result says it worked, and one
    with no result in the window counts as made, like a flavour's call."""
    first, end = _span(path, SCAN_CEILING, before, since)

    def walk() -> Iterator[Edit]:
        pending: Dict[bytes, List[Edit]] = {}
        with path.open("rb") as fh:
            fh.seek(first)
            pos = first
            for raw in fh:
                if pos >= end:
                    break
                pos += len(raw)
                if _EDIT_MARKER not in raw:
                    done = next((tid for tid in pending if tid in raw), None) if pending else None
                    if done is not None:
                        edits = pending.pop(done)
                        if not _claude_result_failed(raw):
                            yield from edits
                    else:
                        call = _claude_shell_call(raw, project)
                        if call is not None:
                            pending[call[0]] = call[1]
                    continue
                if needle is not None and needle not in raw:
                    continue
                obj = parse_line(raw.decode("utf-8", errors="replace"))
                if obj is None or obj.get("type") != "user":
                    continue
                content = (obj.get("message") or {}).get("content")
                results = [b for b in content or [] if isinstance(b, dict) and b.get("type") == "tool_result"] \
                    if isinstance(content, list) else []
                if len(results) != 1 or results[0].get("is_error"):
                    continue
                edit = recorded_edit(obj.get("toolUseResult"))
                if edit is not None:
                    added, removed = diff_counts(edit[1])
                    yield Edit(edit[0], edit[1], edit[2], obj.get("timestamp"), added=added, removed=removed)
        for edits in pending.values():
            yield from edits

    return walk(), first


def _windows(path: Path, first: int, end: int) -> Iterator[List[Tuple[int, str]]]:
    """The complete lines of ``path`` from the line boundary ``first`` up to
    byte ``end``, as ``(byte offset, text)`` in groups of about
    :data:`FLAVOR_WINDOW` bytes."""
    with path.open("rb") as fh:
        fh.seek(first)
        pos = first
        chunk: List[Tuple[int, str]] = []
        used = 0
        for raw in fh:
            if pos >= end:
                break
            offset, pos = pos, pos + len(raw)
            if not raw.strip():
                continue
            chunk.append((offset, raw.decode("utf-8", errors="replace")))
            used += len(raw)
            if used >= FLAVOR_WINDOW:
                yield chunk
                chunk, used = [], 0
        if chunk:
            yield chunk


def _flavor_edits(path: Path, flavor: str, before: Optional[int] = None,
                  since: Optional[int] = None, project: Optional[str] = None) -> Tuple[Iterator[Edit], int]:
    """``(edits, offset)`` from the flavour's own entry builder, in file
    order, bounded like :func:`_claude_edits`. A call's outcome can sit in the
    next window, so a successful-looking edit with no result yet is held back
    and its lines are read again with that window — never split from its
    result. A call whose result lies past ``before`` has none here and counts
    as made, like a call the transcript ends on."""
    build = FLAVORS[flavor][0]
    first, end = _span(path, FLAVOR_SCAN_CEILING, before, since)

    def walk() -> Iterator[Edit]:
        carried: List[Tuple[int, str]] = []
        seen: Set[Tuple[int, int]] = set()
        windows = _windows(path, first, end)
        window = next(windows, None)
        while window is not None:
            following = next(windows, None)
            final = following is None
            lines = carried + window
            entries = build(lines)
            per_line: Dict[int, int] = {}
            waiting: Optional[int] = None
            for e in entries:
                if e.get("kind") != "tool_call" or not isinstance(e.get("offset"), int):
                    continue
                offset = e["offset"]
                n = per_line.get(offset, 0)
                per_line[offset] = n + 1
                action = e.get("action")
                if not isinstance(action, dict) or action.get("verb") not in _EDIT_VERBS or (offset, n) in seen:
                    continue
                if e.get("result") is None and not final and lines[-1][0] - offset <= FLAVOR_WINDOW * 2:
                    waiting = offset if waiting is None else min(waiting, offset)
                    continue
                seen.add((offset, n))
                if e.get("error"):
                    continue
                yield from _steps_of(action, e.get("timestamp"), project)
            carried = [line for line in lines if waiting is not None and line[0] >= waiting]
            window = following

    return walk(), first


def _steps_of(action: Dict[str, Any], ts: Any, project: Optional[str]) -> Iterator[Edit]:
    """The edits a built step stands for: its own, or a shell command's moves."""
    if action.get("verb") == "ran":
        yield from _shell_edits(action.get("command"), ts, project)
        return
    edit = _edit_of(action, ts)
    if edit is not None:
        yield edit


def _edit_of(action: Dict[str, Any], ts: Any) -> Optional[Edit]:
    """The :class:`Edit` a built step stands for, or None for a step that
    changed no line (an edit with no diff — the Claude fold skips these too)."""
    path = action.get("path")
    if not isinstance(path, str) or not path:
        return None
    if action.get("verb") == "deleted":
        return Edit(path, [], False, ts, deleted=True)
    diff = action.get("diff")
    if not isinstance(diff, dict) or not diff.get("hunks"):
        return None
    return Edit(
        path, diff["hunks"], bool(action.get("created")), ts,
        added=int(action.get("added") or 0), removed=int(action.get("removed") or 0),
        truncated=bool(diff.get("truncated")),
    )


def _absolute(path: str) -> bool:
    return PureWindowsPath(path).is_absolute() or path.startswith(("/", "\\"))


def _resolved(path: str, project: Optional[str], flavor: str) -> str:
    """The path an edit names, made absolute against the project folder when
    the agent recorded it relative (a Codex patch names files from its
    working folder). Claude records absolute paths and is left untouched."""
    if flavor == "claude" or not project or not path or _absolute(path):
        return path
    return posixpath.normpath(project.replace("\\", "/").rstrip("/") + "/" + path.replace("\\", "/"))


def _edits(path: Path, flavor: str, project: Optional[str], needle: Optional[bytes] = None,
           before: Optional[int] = None, since: Optional[int] = None) -> Tuple[Iterator[Edit], int]:
    if flavor == "claude":
        return _claude_edits(path, needle, before, since, project)
    edits, offset = _flavor_edits(path, flavor, before, since, project)
    return (e._replace(path=_resolved(e.path, project, flavor)) for e in edits), offset


def _display(path: str, project: Optional[str]) -> str:
    """``path`` relative to the project folder when it sits under it, else
    the full path — forward slashes either way."""
    shown = path.replace("\\", "/")
    if project:
        root = project.replace("\\", "/").rstrip("/")
        if shown.lower().startswith(root.lower() + "/"):
            return shown[len(root) + 1:]
    return shown


def changed_files(path: Path, project_dir: Optional[str], flavor: str = "claude",
                  before: Optional[int] = None) -> Dict[str, Any]:
    """Every file the session's edits touched, folded per file.

    One call reads one window of the transcript: the newest, or the one that
    ends at ``before`` (the ``next_cursor`` of the window after it). The
    answer's ``next_cursor`` is the byte offset the window starts at, to pass
    back as ``before`` for the next older one, and None once the start of the
    transcript is read. A file edited in several windows is a row in each,
    with that window's counts; the caller merges them.

    ``files`` rows are ``{path, key, status, additions, deletions, steps}``:
    ``path`` is what the panel shows, ``key`` the recorded path the diff
    route takes back. ``status`` is ``A`` when the session's first touch
    created the file, ``M`` otherwise, and ``D`` when a step deleted it or —
    best effort — when the file is gone from disk while the project folder is
    still there (with the folder gone, a missing file says nothing, so
    nothing is marked). A later edit of a deleted file makes it ``M`` again.

    A file a shell command removed (``rm``, ``git rm``) or moved (``mv``,
    ``git mv``) is a row too — ``D``, or ``R`` with ``old_path`` — carrying
    ``via``, the command. ``unsure`` says a command also did something the
    fold could not name (a glob, a variable, ``xargs``), so the list may be
    short: the repo diff reads the disk instead.
    """
    edits, offset = _edits(path, flavor, project_dir, before=before)
    files: Dict[str, Dict[str, Any]] = {}
    unsure = False
    for edit in edits:
        if edit.unsure:
            unsure = True
            continue
        row = files.get(_key(edit.path))
        if row is None:
            row = files[_key(edit.path)] = {
                "path": _display(edit.path, project_dir), "key": edit.path,
                "status": STATUS_ADDED if edit.created else STATUS_MODIFIED,
                "additions": 0, "deletions": 0, "steps": 0,
            }
        if edit.deleted:
            row["status"] = STATUS_DELETED
        elif edit.renamed_from:
            if row["steps"] == 0 or row["status"] == STATUS_DELETED:
                row["status"] = STATUS_RENAMED
            row["old_path"] = _display(edit.renamed_from, project_dir)
        elif row["status"] == STATUS_DELETED:
            row["status"] = STATUS_MODIFIED
        if edit.via:
            row["via"] = edit.via
        elif row["status"] != STATUS_DELETED:
            row.pop("via", None)
        row["additions"] += edit.added
        row["deletions"] += edit.removed
        row["steps"] += 1
    project_exists = bool(project_dir) and Path(str(project_dir)).is_dir()
    if project_exists:
        for row in files.values():
            if not Path(row["key"]).exists():
                row["status"] = STATUS_DELETED
    rows = sorted(files.values(), key=lambda r: r["path"].lower())
    return {
        "files": rows,
        "counts": {
            "additions": sum(r["additions"] for r in rows),
            "deletions": sum(r["deletions"] for r in rows),
        },
        "partial": offset > 0,
        "next_cursor": offset or None,
        "project_exists": project_exists,
        "unsure": unsure,
    }


def file_steps(path: Path, key: str, max_bytes: int = DIFF_FULL_BYTES,
               flavor: str = "claude", project_dir: Optional[str] = None,
               since: Optional[int] = None) -> Optional[Dict[str, Any]]:
    """The diffs of every edit the session made to ``key``, in order, all
    together capped at ``max_bytes``; None when the session never edited
    that file (so only a path the list handed out is ever answered).
    ``since`` is the oldest ``next_cursor`` the panel has loaded: the read
    covers everything the list does, not just the newest window."""
    # The recorded path as it sits in the JSON line, to skip every other
    # edit before parsing. Only when it round-trips as plain ASCII: a line
    # may hold non-ASCII raw or \u-escaped, and a missed match would drop
    # a real step — without the needle every edit line is parsed instead.
    escaped = json.dumps(key)[1:-1]
    needle = escaped.encode("ascii") if escaped.isascii() and "\\u" not in escaped else None
    edits, offset = _edits(path, flavor, project_dir, needle, since=since)
    target = _key(key)
    steps: List[Dict[str, Any]] = []
    budget = max_bytes
    truncated = False
    found = False
    for edit in edits:
        if _key(edit.path) != target:
            continue
        found = True
        if truncated:
            continue
        diff = cap_diff(edit.hunks, budget)
        used = sum(len(line.encode("utf-8", errors="replace")) + 1 for h in diff["hunks"] for line in h["lines"])
        budget -= used
        step: Dict[str, Any] = {"timestamp": edit.ts, "created": edit.created, "diff": diff}
        if edit.deleted:
            step["deleted"] = True
        if edit.renamed_from:
            step["renamed_from"] = _display(edit.renamed_from, project_dir)
        if edit.via:
            step["via"] = edit.via
        steps.append(step)
        if diff["truncated"] or edit.truncated or budget <= 0:
            truncated = True
    if not found:
        return None
    return {"steps": steps, "truncated": truncated, "partial": offset > 0}


# ------------------------------------------------------------- the file itself
#
# The panel's File view and Open on PC act on the file as it is now on
# disk, so they read the file system — but only at a path the session's own
# edits name. That set is the jail: a request path is looked up in the fold,
# never joined to anything and opened, so `..`, another absolute path or a
# file the session only read is ``file_not_found`` before any disk access.

VIEW_MAX_BYTES = 256 * 1024

FILE_NOT_FOUND = "file_not_found"
FILE_DELETED = "deleted"
FILE_TOO_LARGE = "too_large"
FILE_NOT_TEXT = "not_text"


class FileRefusal(Exception):
    """Why a changed file can't be shown, as its own ``reason``; ``size`` is
    the file's size on disk for ``too_large``."""

    def __init__(self, reason: str, size: Optional[int] = None) -> None:
        super().__init__(reason)
        self.reason = reason
        self.size = size


def changed_file_path(path: Path, requested: str, flavor: str = "claude",
                      project_dir: Optional[str] = None, since: Optional[int] = None) -> Optional[str]:
    """The absolute path of the file ``requested`` names, when this session's
    edits touched it; None otherwise.

    ``requested`` is a ``key`` the list handed out, or a path a Chat step
    recorded: relative paths resolve against the project folder exactly as the
    fold resolves them (:func:`_resolved`), so both match the same row. A
    recorded path that is still relative (no project folder to resolve it
    against) names no file on disk, so it is None too.
    """
    target = _key(_resolved(requested, project_dir, flavor))
    # No raw-line needle (unlike file_steps): a Chat step's spelling of the
    # path may differ in case or slashes from the line, and a miss here would
    # refuse a file the session did edit. The fold costs the same as the list.
    edits, _offset = _edits(path, flavor, project_dir, since=since)
    # The first spelling, as the list's ``key`` keeps it: a later step may
    # record the same file in another case or with other slashes.
    found = next((edit.path for edit in edits if _key(edit.path) == target), None)
    if found is None or not _absolute(found):
        return None
    return found


def read_text_file(target: str, max_bytes: int = VIEW_MAX_BYTES) -> str:
    """The text of ``target``, at most ``max_bytes``, else :class:`FileRefusal`.

    ``deleted`` when nothing is there, ``too_large`` past the cap (read never
    starts), ``not_text`` for a NUL byte or bytes that aren't UTF-8 (a BOM is
    dropped). Any other ``OSError`` propagates: the route's ``read_failed``.
    """
    file = Path(target)
    try:
        size = file.stat().st_size
    except (FileNotFoundError, NotADirectoryError):
        raise FileRefusal(FILE_DELETED) from None
    if not file.is_file():
        raise FileRefusal(FILE_NOT_TEXT)
    if size > max_bytes:
        raise FileRefusal(FILE_TOO_LARGE, size)
    with file.open("rb") as fh:
        data = fh.read(max_bytes + 1)
    if len(data) > max_bytes:   # it grew between the stat and the read
        raise FileRefusal(FILE_TOO_LARGE, len(data))
    if b"\x00" in data:
        raise FileRefusal(FILE_NOT_TEXT)
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise FileRefusal(FILE_NOT_TEXT) from None

"""Files an agent sends to the owner's chat view, any harness.

An agent in a launcher session posts ``{path, caption}`` to its session's
outbox (``POST /api/claude-code/sessions/{sid}/outbox``, loopback-only). The
file is checked here, **copied** into the launcher's own runtime store, and
listed for the Chat pane, which renders it inline (image, PDF, text) under
its caption, an HTML document in a sandbox that runs no script, or as a
download-only card (zip, gz, tgz, 7z). Copying at post time means what the owner sees is what the
agent sent, whatever happens to the source afterwards.

Claude's own ``SendUserFile`` tool call reaches the same chat through the
transcript instead (``/transcript/file``); its listed paths go through
:func:`read_source`, the same guards, read live from disk.

**Guards**, each refusing with its own :class:`OutboxRefusal` reason:

* ``out_of_root`` — the path, fully resolved (``..``, symlinks and
  junctions included), must sit under the session's own folder or a declared
  scratch root (``outbox_scratch_roots``). Compared by path components, so
  ``proj-evil`` is not inside ``proj``. The owner's
  ``outbox_allow_any_local_path`` setting (:class:`Roots`) lets any file on a
  local drive through; a network or device path stays refused.
* ``secret_file`` — with that setting on, a path on the fixed list
  :mod:`src.session_view.files.protected_paths` never opens.
* ``not_found`` / ``not_a_file`` — nothing there, or a directory.
* ``too_large`` — over the kind's cap (:data:`MAX_FILE_BYTES`, or
  :data:`MAX_HTML_BYTES` for HTML), checked on the stat *and* on
  the bytes actually read, so a file growing under the read cannot slip past.
* ``type_not_allowed`` — the extension is not on :data:`ALLOWED_TYPES`.
* ``content_mismatch`` — the bytes are not what the extension claims (a
  ``.png`` that is not a PNG, a ``.txt`` that is not UTF-8 text). The served
  media type comes from this check, never from the caller.

Store: ``<audit dir>/outbox/<sid>/`` — ``index.json`` plus one file per
entry, named by a launcher-generated id. Follows ``LAUNCHER_AUDIT_DIR`` like
the dispatch briefs, so a test or gate run never writes into the
checkout's live ``webapp/``. Bounded: a session keeps its newest
:data:`MAX_ENTRIES_PER_SESSION`, and every post prunes sessions untouched for
:data:`OUTBOX_TTL`.

Webapp-only: not on the session-host import closure (CLAUDE.md
"session-host"), so a change here never needs a ``:8446`` restart.
"""

from __future__ import annotations

import logging
import os
import re
import shutil
import sys
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

from src import runtime_files
from src._json_io import atomic_write_json, read_json_or
from src.audit import AUDIT_DIR_ENV, PROJECT_ROOT
from src.session_view.files import protected_paths
from src.session_view.files.image_sniff import IMAGE_MAGIC, sniff_image

logger = logging.getLogger(__name__)

MAX_FILE_BYTES = 15 * 1024 * 1024
# A self-contained HTML report carries its images as base64 `data:` URIs,
# about a third larger than the images themselves, so it gets more room.
MAX_HTML_BYTES = 25 * 1024 * 1024
MAX_CAPTION_CHARS = 500
MAX_NAME_CHARS = 200
MAX_ENTRIES_PER_SESSION = 50
OUTBOX_TTL = 7 * 24 * 3600

# Extension -> kind. Nothing a browser would sniff into something else: an
# image is served as the type its own bytes prove, a PDF as a PDF, every text
# kind as text/plain, and HTML only under a CSP sandbox that runs no script
# (HTML_CSP). SVG stays out: it is an image a browser would run.
ALLOWED_TYPES: Dict[str, str] = {
    ".png": "image", ".jpg": "image", ".jpeg": "image", ".gif": "image", ".webp": "image",
    ".pdf": "pdf",
    ".txt": "text", ".log": "text",
    ".md": "markdown", ".markdown": "markdown",
    ".html": "html", ".htm": "html",
    ".zip": "archive", ".gz": "archive", ".tgz": "archive", ".7z": "archive",
}
TEXT_MEDIA = "text/plain; charset=utf-8"
HTML_MEDIA = "text/html; charset=utf-8"
# What an HTML document may do wherever it opens: an opaque origin with no
# script (`sandbox` with no allow-* token), and nothing fetched from outside
# itself, so opening it cannot call the launcher's API or tell anyone it was
# read. The Chat pane's viewer repeats it as a <meta> in the srcdoc.
HTML_CSP = "sandbox; default-src 'none'; img-src data: blob:; style-src 'unsafe-inline'; font-src data:"
PDF_MEDIA = "application/pdf"
# An archive is download-only: never rendered, so it is served as opaque bytes.
ARCHIVE_MEDIA = "application/octet-stream"
# Extension -> the leading bytes its content must start with. Extension and
# magic must agree; a type is one row here plus one in ALLOWED_TYPES. Bare
# .tar (signature at byte 257), .rar and zip-in-disguise office/package types
# are deliberately not in the set.
ARCHIVE_MAGIC: Dict[str, bytes] = {
    ".zip": b"PK\x03\x04",
    ".gz": b"\x1f\x8b",
    ".tgz": b"\x1f\x8b",
    ".7z": b"7z\xbc\xaf\x27\x1c",
}

# Every media type a sent file is ever served as. The image types come from
# src.session_view.files.image_sniff.IMAGE_MAGIC — one magic-byte table for both the
# transcript's inline images and this outbox.
SERVED_MEDIA = frozenset(
    [media for _, media in IMAGE_MAGIC] + ["image/webp", PDF_MEDIA, TEXT_MEDIA, HTML_MEDIA, ARCHIVE_MEDIA]
)
# A session-host id or an entry id: both launcher-made. Anything else never
# becomes a directory or file name here.
_SAFE_ID = re.compile(r"^[A-Za-z0-9_-]{1,64}$")

# One webapp process writes the store; this keeps two posts to one session
# from interleaving their read-modify-write of its index.
_LOCK = threading.Lock()


class OutboxRefusal(ValueError):
    """A file the outbox will not take, with a machine-readable ``reason``."""

    def __init__(self, reason: str, message: str) -> None:
        super().__init__(message)
        self.reason = reason
        self.message = message


def _resolve_outbox_dir() -> Path:
    # Mirrors src.audit's resolution of the same variable.
    override = os.environ.get(AUDIT_DIR_ENV, "").strip()
    return (Path(override) if override else PROJECT_ROOT / "webapp") / "outbox"


OUTBOX_DIR = _resolve_outbox_dir()


# ------------------------------------------------------------------ guards


def _is_network_or_device(text: str) -> bool:
    """A UNC or device path (``\\\\host\\share``, ``\\\\?\\``, ``\\\\.\\pipe``),
    judged on the text alone."""
    return text.replace("/", "\\").startswith("\\\\")


def resolve_root(raw: str) -> Path:
    """The fully resolved folder a declared root names (``%VAR%`` and ``~``
    expanded). Raises :class:`OutboxRefusal` for a network or device path,
    refused before any filesystem call (resolving one makes Windows open an
    SMB connection), and for a path that does not resolve. The one place a
    root becomes a path, so the Settings editor and the send guards cannot
    disagree about what a root means."""
    text = os.path.expanduser(os.path.expandvars(str(raw or "").strip()))
    if not text:
        raise OutboxRefusal("bad_request", "no folder given")
    if _is_network_or_device(text):
        raise OutboxRefusal("out_of_root", "network and device paths are not accepted")
    try:
        return Path(text).resolve(strict=True)
    except (OSError, RuntimeError):
        raise OutboxRefusal("not_found", "the folder does not exist") from None


def check_root(raw: str, others: Iterable[str] = (), *, forgive_missing: bool = False) -> None:
    """Raises ``ValueError`` (one distinct message per condition) unless
    ``raw`` is a folder worth saving as a send root: not a network or device
    path, not a drive root, existing, a folder rather than a file, and not
    the same folder as an entry of ``others``. ``forgive_missing`` lets an
    entry that was already saved pass when its folder has since gone."""
    label = str(raw or "").strip()
    try:
        resolved = resolve_root(raw)
    except OutboxRefusal as exc:
        if exc.reason == "bad_request":
            raise ValueError("Enter a folder path.") from None
        if exc.reason == "out_of_root":
            raise ValueError(f"{label}: network and device paths are not accepted.") from None
        if forgive_missing:
            return
        raise ValueError(f"{label}: that folder does not exist.") from None
    if resolved == Path(resolved.anchor):
        raise ValueError(f"{label}: a whole drive is too broad; pick a folder on it.")
    if not resolved.is_dir():
        raise ValueError(f"{label}: that is a file, not a folder.")
    for other in others:
        try:
            twin = resolve_root(other)
        except OutboxRefusal:
            continue
        if os.path.normcase(str(twin)) == os.path.normcase(str(resolved)):
            raise ValueError(f"{label}: that folder is already in the list.")


NETWORK_MESSAGE = "network and device paths are not accepted"
OUTSIDE_MESSAGE = "the file is outside the session's folder and every declared scratch root"
# What the refusal says while the setting that would open the file is off.
ANYWHERE_HINT = "turn on “Open files anywhere” in Settings › Folders to open it"
# GetDriveTypeW answers naming a drive on this PC: removable, fixed, CD, RAM.
# A network drive and an unestablished one are not on the list.
_LOCAL_DRIVE_TYPES = (2, 3, 5, 6)


class Roots(List[Path]):
    """The folders a file may be opened from. ``anywhere`` is the owner's
    "open files anywhere" setting: any local drive then counts, and
    :mod:`src.session_view.files.protected_paths` stays closed. ``keep_closed`` adds
    paths the settings name as secrets."""

    def __init__(
        self, folders: Iterable[Path] = (), *, anywhere: bool = False, keep_closed: Iterable[str] = (),
    ) -> None:
        super().__init__(folders)
        self.anywhere = anywhere
        self.keep_closed = tuple(keep_closed)
        self._profiles: Dict[Path, bool] = {}

    def never_opened(self, resolved: Path) -> Optional[str]:
        """Why ``resolved`` is on the fixed list, or None."""
        return protected_paths.never_opened(resolved, self.keep_closed, self._profiles)

    def plus(self, folder: Path) -> "Roots":
        """These roots and ``folder``, under the same setting."""
        return Roots([*self, folder], anywhere=self.anywhere, keep_closed=self.keep_closed)


def on_local_drive(resolved: Path) -> bool:
    """Is the resolved path on a drive of this PC, not a share, a mapped
    network drive or a device?"""
    if _is_network_or_device(str(resolved)):
        return False
    if sys.platform != "win32":
        return True
    import ctypes

    return ctypes.windll.kernel32.GetDriveTypeW(resolved.anchor) in _LOCAL_DRIVE_TYPES


def allowed_roots(
    project_dir: Optional[str], scratch_roots: Iterable[str], *,
    anywhere: bool = False, keep_closed: Iterable[str] = (),
) -> Roots:
    """The resolved folders a sent file may come from: the session's own
    folder, then each declared scratch root (``%VAR%`` and ``~`` expanded).
    A root that does not resolve is left out rather than guessed at.
    ``anywhere`` and ``keep_closed`` are :class:`Roots`'s."""
    roots = Roots(anywhere=anywhere, keep_closed=keep_closed)
    for raw in [project_dir or "", *scratch_roots]:
        if not str(raw or "").strip():
            continue
        try:
            roots.append(resolve_root(raw))
        except OutboxRefusal as exc:
            logger.info("ℹ️ outbox root not usable, skipped (%s): %s", exc.reason, Path(str(raw)).name)
    return roots


def is_inside(path: Path, root: Path) -> bool:
    """Is ``path`` ``root`` or below it, compared component by component
    (case-insensitively where the OS is)? A string prefix would count
    ``proj-evil`` as inside ``proj``."""
    p = os.path.normcase(str(path))
    r = os.path.normcase(str(root))
    try:
        return os.path.commonpath([p, r]) == r
    except ValueError:  # different drives
        return False


def sniff_media(kind: str, data: bytes, suffix: str = "") -> Optional[str]:
    """The media type ``data`` proves for ``kind``, or None when it doesn't.
    ``suffix`` (the file's extension) picks an archive's own magic bytes."""
    if kind == "image":
        return sniff_image(data)
    if kind == "pdf":
        return PDF_MEDIA if data.startswith(b"%PDF-") else None
    if kind in ("text", "markdown", "html"):
        if b"\x00" in data:
            return None
        try:
            data.decode("utf-8")
        except UnicodeDecodeError:
            return None
        return HTML_MEDIA if kind == "html" else TEXT_MEDIA
    if kind == "archive":
        magic = ARCHIVE_MAGIC.get(suffix.lower())
        return ARCHIVE_MEDIA if magic and data.startswith(magic) else None
    return None


def kind_of(name: str) -> Optional[str]:
    """The kind a file name's extension allows, else None."""
    return ALLOWED_TYPES.get(Path(name).suffix.lower())


def max_bytes(kind: str) -> int:
    """The size cap for a file of ``kind``."""
    return MAX_HTML_BYTES if kind == "html" else MAX_FILE_BYTES


def read_source(
    path: str, base_dir: Optional[str], roots: List[Path], *, any_text: bool = False,
    check: Optional[Callable[[Path], None]] = None,
) -> Tuple[Path, bytes, str, str]:
    """``(resolved path, bytes, kind, media type)`` of a file the guards
    allow, else raises :class:`OutboxRefusal`.

    ``path`` may be relative: it is taken against ``base_dir`` (the agent's
    working folder). The checks run on the resolved path, in an order that
    never reads a byte of a file outside the roots. ``any_text`` and
    ``check`` are :func:`locate_source`'s.
    """
    resolved, kind, _size = locate_source(path, base_dir, roots, any_text=any_text, check=check)
    limit = max_bytes(kind)
    limit_mb = limit // (1024 * 1024)
    try:
        with resolved.open("rb") as fh:
            data = fh.read(limit + 1)
    except OSError:
        raise OutboxRefusal("not_found", "the file could not be read") from None
    if len(data) > limit:
        raise OutboxRefusal("too_large", f"the file is over the {limit_mb} MB limit")
    media = sniff_media(kind, data, resolved.suffix)
    if media is None:
        raise OutboxRefusal("content_mismatch", f"the file's contents are not a valid {kind} file")
    return resolved, data, kind, media


def resolve_inside(path: str, base_dir: Optional[str], roots: List[Path]) -> Path:
    """The fully resolved file or folder ``path`` names, when it is inside one
    of ``roots`` (or anywhere local, when they say so), else raises
    :class:`OutboxRefusal` (``bad_request``, ``not_found``, ``out_of_root`` or
    ``secret_file``). The path half of every guard here, so a folder listing
    and a file read cannot disagree about what is in reach."""
    text = str(path or "").strip()
    if not text:
        raise OutboxRefusal("bad_request", "no path given")
    # Before any filesystem call: resolving a UNC or device path
    # (`\\host\share`, `\\?\`, `\\.\pipe`) makes Windows open it, which for a
    # remote host means an SMB/WebDAV connection that hands it the user's
    # NTLM hash. A path from a transcript is model-written, so refuse lexically.
    # The text as asked first: off Windows a leading `\\` is not absolute, so
    # the join below would bury it.
    if _is_network_or_device(text):
        raise OutboxRefusal("out_of_root", NETWORK_MESSAGE)
    candidate = Path(text)
    if not candidate.is_absolute():
        if not base_dir:
            raise OutboxRefusal("bad_request", "relative path with no working folder to resolve it against")
        candidate = Path(base_dir) / candidate
    # Again once joined: the working folder itself may be a network one.
    if _is_network_or_device(str(candidate)):
        raise OutboxRefusal("out_of_root", NETWORK_MESSAGE)
    try:
        resolved = candidate.resolve(strict=True)
    except FileNotFoundError:
        raise OutboxRefusal("not_found", "no file at that path") from None
    except (OSError, RuntimeError):
        raise OutboxRefusal("not_found", "the path does not resolve") from None
    reach = roots if isinstance(roots, Roots) else Roots(roots)
    inside = any(is_inside(resolved, root) for root in reach)
    if reach.anywhere:
        if not inside and not on_local_drive(resolved):
            raise OutboxRefusal("out_of_root", NETWORK_MESSAGE)
        why = reach.never_opened(resolved)
        if why is not None:
            raise OutboxRefusal("secret_file", why)
        return resolved
    if inside:
        return resolved
    message = OUTSIDE_MESSAGE
    # Named only where turning it on would open the file.
    if on_local_drive(resolved) and reach.never_opened(resolved) is None:
        message = f"{OUTSIDE_MESSAGE}; {ANYWHERE_HINT}"
    raise OutboxRefusal("out_of_root", message)


def locate_source(
    path: str, base_dir: Optional[str], roots: List[Path], *, any_text: bool = False,
    check: Optional[Callable[[Path], None]] = None,
) -> Tuple[Path, str, int]:
    """``(resolved path, kind, size)`` of a file the guards allow, from its
    path and a stat alone: no byte of it is read. Raises
    :class:`OutboxRefusal` as :func:`read_source` does, for every reason but
    ``content_mismatch``, which only the bytes can show. ``any_text`` takes a
    file whose extension is off :data:`ALLOWED_TYPES` as text (source code,
    JSON, a config file); its bytes must still prove UTF-8 when read.
    ``check`` is a caller's own refusal rule: it gets the resolved path of a
    regular file inside the roots, before any byte is read, and raises
    :class:`OutboxRefusal` to refuse it."""
    resolved = resolve_inside(path, base_dir, roots)
    if not resolved.is_file():
        raise OutboxRefusal("not_a_file", "the path is not a regular file")
    if check is not None:
        check(resolved)
    kind = kind_of(resolved.name) or ("text" if any_text else None)
    if kind is None:
        raise OutboxRefusal(
            "type_not_allowed",
            "only images (png, jpg, gif, webp), PDF, text, markdown, HTML and zip/gzip/7z archive files can be sent",
        )
    limit = max_bytes(kind)
    try:
        size = resolved.stat().st_size
    except OSError:
        raise OutboxRefusal("not_found", "the file could not be read") from None
    if size > limit:
        raise OutboxRefusal("too_large", f"the file is over the {limit // (1024 * 1024)} MB limit")
    return resolved, kind, size


# ------------------------------------------------------------------- store


def is_safe_id(value: str) -> bool:
    """Is ``value`` a launcher-made id fit to become a folder or file name
    here (a session, Job, run or entry id)?"""
    return bool(_SAFE_ID.match(value or ""))


def _session_dir(sid: str) -> Path:
    if not is_safe_id(sid):
        raise OutboxRefusal("bad_request", "not a session id")
    return OUTBOX_DIR / sid


def _read_index(folder: Path) -> Dict[str, Any]:
    raw = read_json_or(
        folder / "index.json", {}, f"outbox index for {folder.name[:8]}", expect=dict
    )
    entries = raw.get("entries")
    rev = raw.get("rev")
    return {
        "rev": rev if isinstance(rev, int) else 0,
        "entries": [e for e in entries or [] if isinstance(e, dict)],
    }


def _prune_sessions(now: float) -> None:
    """Drop every session folder untouched for :data:`OUTBOX_TTL`."""
    try:
        folders = [p for p in OUTBOX_DIR.iterdir() if p.is_dir()]
    except OSError:
        return
    for folder in folders:
        try:
            stale = now - folder.stat().st_mtime > OUTBOX_TTL
        except OSError:
            continue
        if stale:
            shutil.rmtree(folder, ignore_errors=True)
            logger.info("ℹ️ outbox pruned an expired session folder %s", folder.name[:8])


def _clean_caption(caption: Any) -> str:
    text = str(caption or "").strip()
    return text[:MAX_CAPTION_CHARS]


def clean_name(name: str) -> str:
    """A file name fit to show: control and format characters (bidi
    overrides included) out, length bounded. The client still escapes it."""
    cleaned = "".join(ch for ch in name if ch.isprintable())
    return cleaned[:MAX_NAME_CHARS] or "file"


def post(
    sid: str,
    path: str,
    caption: Any,
    base_dir: Optional[str],
    roots: List[Path],
    *,
    now: Optional[float] = None,
) -> Dict[str, Any]:
    """Check ``path``, copy it into ``sid``'s outbox and return its entry.
    Raises :class:`OutboxRefusal` (nothing is written) when a guard refuses."""
    folder = _session_dir(sid)

    def _prune(stamp: float) -> None:
        runtime_files.make_dirs(OUTBOX_DIR)
        _prune_sessions(stamp)

    entry = store(folder, path, caption, base_dir, roots, now=now, before_write=_prune)
    logger.info("ℹ️ outbox %s: %s %d bytes (%s)", sid[:8], entry["kind"], entry["size"], entry["id"][:8])
    return entry


def store(
    folder: Path,
    path: str,
    caption: Any,
    base_dir: Optional[str],
    roots: List[Path],
    *,
    now: Optional[float] = None,
    before_write: Optional[Callable[[float], None]] = None,
) -> Dict[str, Any]:
    """Check ``path`` through :func:`read_source`, copy it into ``folder``
    (``index.json`` plus one file per entry, newest
    :data:`MAX_ENTRIES_PER_SESSION` kept) and return its entry. The one store
    every outbox writes through — a session's and a Job run's — so their
    file rules and entry shape cannot drift. ``before_write`` runs under the
    store lock once the file has passed the guards."""
    _resolved, data, kind, media = read_source(path, base_dir, roots)
    stamp = time.time() if now is None else now
    entry_id = uuid.uuid4().hex
    entry = {
        "id": entry_id,
        "name": clean_name(_resolved.name),
        "caption": _clean_caption(caption),
        "kind": kind,
        "media": media,
        "size": len(data),
        "timestamp": datetime.fromtimestamp(stamp, tz=timezone.utc).isoformat().replace("+00:00", "Z"),
    }
    with _LOCK:
        if before_write is not None:
            before_write(stamp)
        runtime_files.make_dirs(folder)
        runtime_files.save_bytes(folder / entry_id, data)
        index = _read_index(folder)
        entries = index["entries"] + [entry]
        for old in entries[:-MAX_ENTRIES_PER_SESSION]:
            old_id = str(old.get("id") or "")
            if _SAFE_ID.match(old_id):
                (folder / old_id).unlink(missing_ok=True)
        entries = entries[-MAX_ENTRIES_PER_SESSION:]
        atomic_write_json(folder / "index.json", {"rev": index["rev"] + 1, "entries": entries})
    return entry


def folder_listing(folder: Path) -> Dict[str, Any]:
    """``{"rev", "entries"}`` stored in ``folder`` — rev 0 and nothing when
    no file was ever sent there."""
    if not (folder / "index.json").is_file():
        return {"rev": 0, "entries": []}
    return _read_index(folder)


def folder_entry_file(folder: Path, entry_id: str) -> Optional[Tuple[Path, Dict[str, Any]]]:
    """``(stored file, entry)`` for one entry listed in ``folder``, else None."""
    if not _SAFE_ID.match(entry_id or ""):
        return None
    entry = next((e for e in folder_listing(folder)["entries"] if e.get("id") == entry_id), None)
    stored = folder / entry_id
    if entry is None or not stored.is_file():
        return None
    return stored, entry


def listing(sid: str) -> Dict[str, Any]:
    """``{"rev", "entries"}`` for ``sid`` — rev 0 and nothing for a session
    that never sent a file. ``rev`` grows with every post, so a live view
    can tell "unchanged" without comparing lists."""
    try:
        folder = _session_dir(sid)
    except OutboxRefusal:
        return {"rev": 0, "entries": []}
    return folder_listing(folder)


def entry_file(sid: str, entry_id: str) -> Optional[Tuple[Path, Dict[str, Any]]]:
    """``(stored file, entry)`` for one listed entry, else None."""
    try:
        folder = _session_dir(sid)
    except OutboxRefusal:
        return None
    return folder_entry_file(folder, entry_id)

"""The ``"copilot"`` history source: captures of GitHub Copilot CLI sessions.

Copilot CLI keeps one folder per session, ``<state dir>/<session id>/``, named
by a UUID with a ``workspace.yaml`` whose ``id:`` repeats it and an
``events.jsonl`` log, and it reopens a session with ``copilot --resume=<id>``.
A capture of such a session carries that id in its identity header
(``<!-- capture sid="<id>" agent="copilot" ... -->``), so identity here is the
header plus, when the session-state folder is known, the folder itself. A
capture whose identity cannot be established still reads (its body is data) but
comes back with a ``reason`` and ``native: False``, never as an empty history.

Only the standard library is used, so a copy of this folder runs where it lands.
"""

from __future__ import annotations

import hashlib
import html
import re
from pathlib import Path
from typing import Any, Dict, List, Optional

from src.skill_repo.history import register_source

AGENT = "copilot"
MAX_CAPTURE_BYTES = 256 * 1024
_HASH_CHUNK_BYTES = 1024 * 1024
# The header sits in a capture's first lines; a quoted one deeper in is body text.
_HEADER_LINES = 6
_YAML_CAP_BYTES = 64 * 1024
_HEADER_RE = re.compile(r"^<!-- capture (?P<attrs>[^>]*?)-->\s*$", re.MULTILINE)
_ATTR_RE = re.compile(r'(\w+)="([^"]*)"')
# Copilot names a session folder with a UUID; anything else is no session id and
# is never joined onto a path.
_SESSION_ID_RE = re.compile(
    r"\A[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\Z", re.IGNORECASE)
_YAML_ID_RE = re.compile(r"^id:[ \t]*(\S+)[ \t\r]*$", re.MULTILINE)
_PROVENANCE_KEYS = ("schema", "key", "parent_sid", "format", "version")

REASON_OUTSIDE = "Capture path is outside this skill."
REASON_MISSING = "Capture is missing."
REASON_UNAVAILABLE = "Capture is unavailable."
REASON_ENCODING = "Capture encoding is unreadable."
REASON_NO_HEADER = "Capture has no identity header; readable only."
REASON_OTHER_HARNESS = "Capture is from another harness, not Copilot; readable only."
REASON_BAD_SID = "Capture has no valid Copilot session ID; readable only."
REASON_NO_FOLDER = "Copilot has no session folder for this capture; readable only."
REASON_FOLDER_MISMATCH = "Copilot's session folder does not match this capture's ID; readable only."


def _parse_header(text: str) -> Dict[str, str]:
    head = "\n".join(text.splitlines()[:_HEADER_LINES])
    match = _HEADER_RE.search(head)
    if not match:
        return {}
    return {k: html.unescape(v) for k, v in _ATTR_RE.findall(match.group("attrs"))}


def _strip_header(text: str) -> str:
    lines = text.splitlines()
    return "\n".join(ln for i, ln in enumerate(lines) if not (i < _HEADER_LINES and _HEADER_RE.match(ln)))


def _session_folder_reason(state_dir: Path, sid: str) -> str:
    """Why ``sid`` has no matching Copilot session folder under ``state_dir``, or ``""``."""
    try:
        with (state_dir / sid / "workspace.yaml").open("rb") as handle:
            text = handle.read(_YAML_CAP_BYTES).decode("utf-8", errors="replace")
    except OSError:
        return REASON_NO_FOLDER
    match = _YAML_ID_RE.search(text)
    return "" if match and match.group(1).lower() == sid.lower() else REASON_FOLDER_MISMATCH


def _identity_reason(header: Dict[str, str], state_dir: Optional[Path]) -> str:
    if not header:
        return REASON_NO_HEADER
    if header.get("agent", "").lower() != AGENT:
        return REASON_OTHER_HARNESS
    sid = header.get("sid", "")
    if not _SESSION_ID_RE.match(sid):
        return REASON_BAD_SID
    return _session_folder_reason(state_dir, sid) if state_dir is not None else ""


def _read_one(path: Path, state_dir: Optional[Path]) -> Dict[str, Any]:
    try:
        with path.open("rb") as handle:
            raw = handle.read(MAX_CAPTURE_BYTES + 1)
            oversized = len(raw) > MAX_CAPTURE_BYTES
            digest = hashlib.sha256(raw)
            while oversized and (chunk := handle.read(_HASH_CHUNK_BYTES)):
                digest.update(chunk)
    except FileNotFoundError:
        return {"readable": False, "reason": REASON_MISSING}
    except OSError:
        return {"readable": False, "reason": REASON_UNAVAILABLE}
    try:
        # A prefix can end mid-character; an oversized capture is read for its header only.
        text = raw.decode("utf-8", errors="ignore") if oversized else raw.decode("utf-8")
    except UnicodeError:
        return {"readable": False, "reason": REASON_ENCODING}
    header = _parse_header(text)
    reason = _identity_reason(header, state_dir)
    item: Dict[str, Any] = {
        "readable": True, "reason": reason, "native": not reason, "oversized": oversized,
        "revision": digest.hexdigest(), "agent": header.get("agent", ""), "sid": header.get("sid", ""),
        "provenance": {k: header[k] for k in _PROVENANCE_KEYS if k in header},
        # A bot's own chat is a Telegram-plugin shape that only Claude sessions carry.
        "bot_chat": False, "bot_chat_rule": "",
    }
    if not oversized:
        item["body"] = _strip_header(text)
    return item


class CopilotHistory:
    """The ``"copilot"`` history source.

    ``state_dir`` is Copilot's session-state folder; given, a capture is native
    (resumable) only when its session folder exists there and names the same id.
    """

    def __init__(self, state_dir: Optional[Path] = None) -> None:
        self._state_dir = Path(state_dir) if state_dir is not None else None

    def read(self, paths: List[Optional[Path]],
             refusals: Optional[List[str]] = None) -> List[Dict[str, Any]]:
        results: List[Dict[str, Any]] = []
        for index, path in enumerate(paths):
            if path is None:
                reason = refusals[index] if refusals and index < len(refusals) and refusals[index] else REASON_OUTSIDE
                results.append({"readable": False, "reason": reason})
            else:
                results.append(_read_one(path, self._state_dir))
        return results


register_source(AGENT, CopilotHistory)

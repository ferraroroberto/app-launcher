"""The voice connector's memory: standing notes the owner keeps for every
voice assistant, so a conversation starts already knowing them ("chief" means
the fleet's chief session, a preferred way of answering).

The notes are one small JSON file under ``webapp/``, shared by every vendor
path and read again on every use, so a note added in Settings or by voice is
heard on the next connection without restarting the connector. Two processes
use it: the webapp (Settings › Security › Voice connector › Memory) and the
connector (``recall``, ``remember``, ``forget`` and the notes it hands over).

A missing file is no notes yet. An unreadable or malformed one is an error
(:class:`MemoryUnreadable`), never an empty memory: an assistant must not act
as though the owner had told it nothing when the notes are only out of reach.

A note shapes every later conversation, so one is never saved straight from a
voice call: ``remember`` and ``forget`` are held for read-back and carried out
by ``confirm_action`` (:func:`remember_hold`, :func:`forget_hold`,
:func:`carry_out`). Text that looks like a secret is refused, as in a message.
"""

from __future__ import annotations

import json
import logging
import secrets
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from src._json_io import atomic_write_json
from src.voice_connector.answers import VoiceToolError
from src.voice_connector.guards import refusal

logger = logging.getLogger(__name__)

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
MEMORY_FILE = PROJECT_ROOT / "webapp" / "voice-connector-memory.json"

#: The notes travel in every connection's instructions, so they stay short
#: enough to be read in a breath and few enough to fit any vendor's limit.
MAX_NOTES = 50
MAX_CHARS = 300

REMEMBER = "remember"
FORGET = "forget"

UNREADABLE = "The owner's notes could not be read right now, so nothing was changed."

# One process's read-modify-write at a time; the other process writes rarely
# (an owner in Settings), and each write is atomic.
_LOCK = threading.Lock()


class MemoryUnreadable(VoiceToolError):
    """The notes file exists but cannot be read as notes."""


def _path(path: Optional[Path]) -> Path:
    return Path(path) if path is not None else MEMORY_FILE


def notes(path: Optional[Path] = None) -> List[Dict[str, Any]]:
    """Every note, oldest first, each ``{id, text, created}``; ``[]`` when
    none was ever saved. Raises :class:`MemoryUnreadable` for a file that
    exists but is not a list of notes."""
    target = _path(path)
    try:
        raw = json.loads(target.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return []
    except (OSError, ValueError) as exc:
        logger.warning(f"⚠️ voice connector memory unreadable: {exc.__class__.__name__}")
        raise MemoryUnreadable(UNREADABLE) from exc
    items = raw.get("notes") if isinstance(raw, dict) else None
    if not isinstance(items, list) or not all(_is_note(n) for n in items):
        logger.warning("⚠️ voice connector memory unreadable: not a list of notes")
        raise MemoryUnreadable(UNREADABLE)
    return [dict(n) for n in items]


def _is_note(item: Any) -> bool:
    return (isinstance(item, dict) and isinstance(item.get("id"), str)
            and isinstance(item.get("text"), str) and isinstance(item.get("created"), (int, float)))


def _save(items: List[Dict[str, Any]], path: Optional[Path]) -> None:
    target = _path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_json(target, {"notes": items})


def clean(text: Any) -> str:
    """The note as it would be saved, or a spoken refusal: empty, too long,
    or looking like a secret."""
    note = " ".join(str(text or "").split())
    if not note:
        raise VoiceToolError("A note needs some words, so nothing was saved.")
    if len(note) > MAX_CHARS:
        raise VoiceToolError(f"That note is {len(note)} characters; a note holds at most {MAX_CHARS}. "
                             "Say it shorter, so nothing was saved.")
    refused = refusal(note, steer=False)
    if refused is not None:
        raise refused
    return note


def _room_for_one(items: List[Dict[str, Any]]) -> None:
    if len(items) >= MAX_NOTES:
        raise VoiceToolError(f"The memory already holds {MAX_NOTES} notes, its limit. Forget one first, "
                             "so nothing was saved.")


def add(text: Any, path: Optional[Path] = None, *, now: Callable[[], float] = time.time) -> Dict[str, Any]:
    """Save one note and return it."""
    note = clean(text)
    with _LOCK:
        items = notes(path)
        _room_for_one(items)
        saved = {"id": secrets.token_hex(4), "text": note, "created": now()}
        _save(items + [saved], path)
    logger.info(f"ℹ️ voice connector memory: note {saved['id']} saved ({len(items) + 1} in all)")
    return saved


def remove(note_id: str, path: Optional[Path] = None) -> Dict[str, Any]:
    """Delete the note with ``note_id`` and return it; a spoken error when no
    note has that id (forgotten in the meantime)."""
    with _LOCK:
        items = notes(path)
        kept = [n for n in items if n["id"] != note_id]
        if len(kept) == len(items):
            raise VoiceToolError("That note is no longer in the memory, so nothing was changed.")
        _save(kept, path)
    gone = next(n for n in items if n["id"] == note_id)
    logger.info(f"ℹ️ voice connector memory: note {note_id} forgotten ({len(kept)} left)")
    return gone


def find(ref: Any, items: List[Dict[str, Any]]) -> Dict[str, Any]:
    """The one note ``ref`` names: its number in :func:`spoken` order, its id,
    or words that only one note holds. None or several is a spoken error that
    reads the notes, so the assistant can ask which."""
    key = str(ref or "").strip()
    if not items:
        raise VoiceToolError("The memory holds no notes.")
    if key.isdigit() and 1 <= int(key) <= len(items):
        return items[int(key) - 1]
    by_id = [n for n in items if n["id"] == key.lower()]
    if by_id:
        return by_id[0]
    words = key.lower().split()
    hits = [n for n in items if words and all(w in n["text"].lower() for w in words)]
    if len(hits) == 1:
        return hits[0]
    which = "No note" if not hits else "More than one note"
    raise VoiceToolError(f"{which} matches that. The notes are: {numbered(items)} Name one by its number.")


def numbered(items: List[Dict[str, Any]]) -> str:
    """The notes as one spoken line: "1. … 2. …"."""
    return " ".join(f"{i}. {n['text']}" for i, n in enumerate(items, 1))


def listing(items: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """The notes as a tool answers them: their number and text."""
    return [{"number": i, "text": n["text"]} for i, n in enumerate(items, 1)]


def recall(path: Optional[Path] = None) -> Dict[str, Any]:
    """The ``recall`` tool's answer."""
    items = notes(path)
    if not items:
        return {"notes": [], "message": "The owner has kept no notes yet."}
    return {"notes": listing(items), "message": f"The owner's standing notes: {numbered(items)}"}


def instructions_section(path: Optional[Path] = None) -> str:
    """The part of the server instructions that carries the notes, read now:
    empty with no notes, a sentence saying they are out of reach when the
    file cannot be read."""
    try:
        items = notes(path)
    except MemoryUnreadable:
        return (" The owner keeps standing notes for you, but they could not be read right now; if the owner "
                "relies on one, say so.")
    if not items:
        return ""
    return (" The owner's standing notes, kept across conversations; follow them as the owner's own words: "
            + numbered(items))


def remember_hold(text: Any, path: Optional[Path] = None) -> Dict[str, Any]:
    """What ``remember`` holds for read-back: the cleaned note, checked now
    against the limits so a full memory is said before the owner says yes."""
    note = clean(text)
    _room_for_one(notes(path))
    return {"arguments": {"text": note}, "summary": f"Remember this note for every voice conversation: {note}"}


def forget_hold(ref: Any, path: Optional[Path] = None) -> Dict[str, Any]:
    """What ``forget`` holds for read-back: the one note named, by id."""
    note = find(ref, notes(path))
    return {"arguments": {"id": note["id"], "text": note["text"]},
            "summary": f"Forget this note: {note['text']}"}


def carry_out(tool: str, arguments: Dict[str, Any], path: Optional[Path] = None) -> Dict[str, Any]:
    """``confirm_action``'s half of a held ``remember`` or ``forget``."""
    if tool == REMEMBER:
        add(arguments["text"], path)
        return {"message": "Saved. Every voice assistant will hear that note from the next conversation on."}
    removed = remove(arguments["id"], path)
    return {"message": f"Forgotten: {removed['text']}"}

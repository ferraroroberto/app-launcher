"""Did an unconfirmed message to the chief land? Read its chat; never send again.

The session-host's submit verdict is taken the instant the message is typed,
and ``unverified`` or ``pending`` says only that nothing saw it go in. The
chief's own transcript settles it later: a user turn carrying the whole
message, stamped after the send, means the chief has it.

Each send records where the chief's transcript ended just before it was typed,
and every check reads only what was appended since, so a transcript of any size
costs one ``stat`` while it is not growing.
"""

from __future__ import annotations

import logging
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

from src.board.cards import answer_jobs
from src.session_view.reading.transcript import FLAVORS

logger = logging.getLogger(__name__)

# How long a send may show no sign before its row says how to check and can be
# dismissed. The checks go on afterwards: a long chief turn can take it later.
CHECK_WINDOW_S = 10 * 60
# The turn's time is the agent's clock and the send's is ours, both this PC's.
_SKEW_S = 5
_CHUNK_BYTES = 4 * 1024 * 1024
# One check reads at most this much of a backlog; the next one carries on.
_CHECK_BYTES = 4 * _CHUNK_BYTES
# A line past this (a stack of base64 screenshots) is no typed message.
_LINE_BYTES = 32 * 1024 * 1024

_NO_SIGN = "no sign of it in the chief's chat yet: open the chief's chat to check, then dismiss this row"
_UNREADABLE = "the chief's chat could not be read to check: open it yourself, then dismiss this row"
_NO_RECORD = "nothing was kept to check it with: open the chief's chat yourself, then dismiss this row"


def _norm(text: str) -> str:
    return " ".join(str(text or "").split())


def note_sending(key: str, text: str, path: Optional[Path], flavor: str,
                 now: Optional[float] = None) -> None:
    """Record, before it is typed, what job ``key`` sends and where to look for it."""
    offset = 0
    if path is not None:
        try:
            offset = path.stat().st_size
        except OSError:
            path = None
    answer_jobs.note_sent(key, {
        "at": time.time() if now is None else now, "text": _norm(text),
        "path": str(path or ""), "offset": offset, "flavor": flavor,
    })


def _after(entry: Dict[str, Any], since: float, until: Optional[float]) -> bool:
    try:
        at = datetime.fromisoformat(str(entry.get("timestamp")).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return False  # a turn with no time cannot be placed after the send
    return at >= since - _SKEW_S and (until is None or at < until - _SKEW_S)


def _scan(path: Path, offset: int, flavor: str, text: str, since: float,
          until: Optional[float]) -> Tuple[bool, int, bool]:
    """``(found, next offset, read to the end)`` for the lines from ``offset``."""
    build = FLAVORS.get(flavor, FLAVORS["claude"])[0]
    size = path.stat().st_size
    if offset > size:
        offset = 0  # the file was rewritten
    read, span = 0, _CHUNK_BYTES
    with path.open("rb") as fh:
        while offset < size and read < _CHECK_BYTES:
            fh.seek(offset)
            raw = fh.read(span)
            cut = raw.rfind(b"\n")
            if cut < 0:
                if offset + len(raw) >= size:
                    return False, offset, True  # a line still being written
                if span < _LINE_BYTES:
                    span *= 2
                else:
                    offset += len(raw)
                continue
            lines, pos = [], offset
            for chunk in raw[:cut].split(b"\n"):
                lines.append((pos, chunk.decode("utf-8", errors="replace")))
                pos += len(chunk) + 1
            for entry in build(lines, uncapped=True):
                if (entry.get("kind") == "user" and not entry.get("sidechain")
                        and text in _norm(entry.get("text")) and _after(entry, since, until)):
                    return True, offset, True
            offset, read, span = offset + cut + 1, read + cut + 1, _CHUNK_BYTES
    return False, offset, offset >= size


def _follow(sent: Dict[str, Any], path: Path, flavor: str) -> None:
    """Point ``sent`` at a transcript it did not record the end of.

    A new file (a ``/clear``) is read whole; a long resumed one only from its
    last :data:`_CHECK_BYTES`, where anything typed since the send is.
    """
    try:
        offset = max(0, path.stat().st_size - _CHECK_BYTES)
    except OSError:
        offset = 0
    sent.update(path=str(path), offset=offset, flavor=flavor)


def waiting(jobs: Any) -> bool:
    """Whether any job in ``jobs`` is a chief send still unconfirmed."""
    return any(
        j.get("kind") == answer_jobs.CHIEF_SEND and j.get("state") == answer_jobs.UNCONFIRMED
        for j in jobs
    )


def recheck(current: Optional[Path], flavor: str, now: Optional[float] = None) -> None:
    """Look for every unconfirmed chief send; ``current`` is the chief's transcript now.

    Found: the job is done. Not found after :data:`CHECK_WINDOW_S`: it stays
    unconfirmed, says how to check and can be dismissed. Nothing is ever sent.
    """
    moment = time.time() if now is None else now
    jobs = answer_jobs.chief_sends()
    for job in jobs:
        if job["state"] != answer_jobs.UNCONFIRMED:
            continue
        sent = dict(job.get("sent") or {})
        found, caught_up, readable = False, True, False
        if sent.get("text"):
            # An identical later message owns the turns from its own send on.
            later = [
                s["at"] for s in (j.get("sent") or {} for j in jobs)
                if s.get("text") == sent["text"] and s["at"] > sent["at"]
            ]
            path = Path(sent["path"]) if sent["path"] else current
            if path is not None:
                if not sent["path"]:
                    _follow(sent, path, flavor)
                try:
                    found, sent["offset"], caught_up = _scan(
                        path, sent["offset"], sent["flavor"], sent["text"], sent["at"],
                        min(later, default=None),
                    )
                    readable = True
                except OSError as exc:
                    logger.warning("⚠️ chief chat unreadable while checking a send: %s", exc.__class__.__name__)
                # A /clear or a restarted chief writes a new file: follow it.
                if not found and caught_up and current is not None and current != path:
                    _follow(sent, current, flavor)
                    caught_up = False
        if found:
            answer_jobs.settle_unconfirmed(job["key"], sent=sent, state=answer_jobs.DONE,
                                           reason="", detail="chief told", now=moment)
            logger.info("ℹ️ Board answer chief (%s): found in the chief's chat, done", job["key"][:8])
            continue
        changes: Dict[str, Any] = {"sent": sent} if sent else {}
        since = sent.get("at") or float(job.get("updated_at") or 0)
        if not job.get("dismissible") and caught_up and moment - since >= CHECK_WINDOW_S:
            if not sent.get("text"):
                why, said = _NO_RECORD, "no record of what was typed"
            elif readable:
                why, said = _NO_SIGN, "not in the chief's chat"
            else:
                why, said = _UNREADABLE, "the chat could not be read"
            changes.update(dismissible=True, reason=why)
            logger.warning("⚠️ Board answer chief (%s): still unconfirmed, %s", job["key"][:8], said)
        if changes and any(job.get(name) != value for name, value in changes.items()):
            answer_jobs.settle_unconfirmed(job["key"], **changes)

"""Whole lines of a transcript file by byte offset: the reads every page,
live tick and rewind check is built from. Each reads only the bytes it is
asked for; what bounds a request is the caller's budget."""

from __future__ import annotations

from pathlib import Path
from typing import List, Optional, Tuple

from src.transcript_flavors._shared import Line


def read_lines_before(path: Path, start: int, end: int) -> Tuple[List[Line], Optional[int]]:
    """Complete lines of ``path`` that begin in ``[start, end)``.

    Returns ``(lines, oldest_offset)`` — each line as ``(byte offset,
    decoded text)`` in file order, and the offset of the oldest line kept
    (``None`` when the window held no complete line). A line torn at
    ``start`` is dropped — its start lies before the window, so the *next*
    (older) window contains it whole — unless ``start`` is 0 or the byte
    before it is a newline, in which case nothing is torn. Raises OSError on
    a read failure; callers turn that into a distinct "read failed".
    """
    if end <= start:
        return [], None
    read_from = start - 1 if start > 0 else 0
    with path.open("rb") as fh:
        fh.seek(read_from)
        raw = fh.read(end - read_from)
    if start > 0:
        # raw[0] is the byte *before* the window: a newline means the window
        # starts on a line boundary; anything else means a torn first line.
        if raw[:1] == b"\n":
            raw = raw[1:]
            pos = start
        else:
            cut = raw.find(b"\n")
            if cut < 0:
                return [], None
            raw = raw[cut + 1:]
            pos = start + cut  # the dropped prefix spanned [start-1, start+cut)
    else:
        pos = 0
    lines: List[Line] = []
    oldest: Optional[int] = None
    for chunk in raw.split(b"\n"):
        offset = pos
        pos += len(chunk) + 1
        if not chunk.strip():
            continue
        if oldest is None:
            oldest = offset
        lines.append((offset, chunk.decode("utf-8", errors="replace")))
    return lines, oldest


def read_lines_from(path: Path, start: int, span: int, eof: int) -> Tuple[List[Line], int]:
    """Complete lines of ``path`` starting exactly at ``start`` — a known
    line boundary, unlike :func:`read_lines_before`'s arbitrary window edge
    — for up to ``span`` bytes.

    Returns ``(lines, end)``: ``end`` is the byte position just past the
    last complete line kept. A line torn at the window's far edge is
    dropped (``end`` stops before it) unless the window reached ``eof``, in
    which case the file has nothing more to complete it with, so it counts
    as whole. ``(``[]``, start)`` means nothing complete fit — the caller
    widens ``span`` and reads the same ``start`` again.
    """
    with path.open("rb") as fh:
        fh.seek(start)
        raw = fh.read(span)
    end = start + len(raw)
    if end < eof:
        cut = raw.rfind(b"\n")
        if cut < 0:
            return [], start
        raw = raw[:cut]
        end = start + cut + 1
    lines: List[Line] = []
    pos = start
    for chunk in raw.split(b"\n"):
        offset = pos
        pos += len(chunk) + 1
        if chunk.strip():
            lines.append((offset, chunk.decode("utf-8", errors="replace")))
    return lines, end


def line_at(path: Path, offset: int, cap: int) -> Optional[str]:
    """The whole line starting at byte ``offset``, or None when ``offset``
    doesn't start a line or the line runs past ``cap`` bytes. Raises OSError
    on a read failure."""
    with path.open("rb") as fh:
        if offset > 0:
            fh.seek(offset - 1)
            if fh.read(1) != b"\n":
                return None
        raw = fh.read(cap + 1)
    end = raw.find(b"\n")
    if end < 0:
        if len(raw) > cap:
            return None
        end = len(raw)
    return raw[:end].decode("utf-8", "replace")

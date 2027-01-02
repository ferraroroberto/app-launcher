"""One capture's rendered screen, kept between polls and fed only what was added.

Rendering a whole capture tail is tens of milliseconds of pyte work that holds
the GIL, so it slows every other request in the process, and a session that is
printing changes its capture between any two polls. :class:`CaptureScreen` keeps
the terminal emulator alive and feeds it the bytes written since the last read.

It is good for a bounded stretch: once the added bytes reach the tail size, the
owner starts a new one from the file's tail, so a screen never depends on more
than two tails of history and a misread sequence cannot stay on it for good.

Not thread-safe: the owner serialises :meth:`extend`.
"""

from __future__ import annotations

import codecs
import os
from pathlib import Path
from typing import List, Optional, Tuple

from src.vt_snapshot import MirrorStream, MutedScreen

Stamp = Tuple[int, int]


def read_bytes(path: Path, start: int) -> Optional[bytes]:
    """The file from ``start`` to its end, or ``None`` when it can't be read."""
    try:
        with open(path, "rb") as fh:
            fh.seek(start)
            return fh.read()
    except OSError:
        return None


class CaptureScreen:
    """A ``cols`` x ``rows`` screen showing the capture up to :attr:`offset`."""

    def __init__(self, rows: int, cols: int, start: int, budget: int) -> None:
        self.offset = start
        self.stamp: Optional[Stamp] = None
        self.lines: List[str] = []
        self._budget = budget
        self._added = 0
        # A tail that starts mid-file is fed from its first whole line, so the
        # render never begins inside an escape sequence.
        self._skip_line = start > 0
        self._decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
        self._held = ""
        self._screen = MutedScreen(max(20, int(cols)), max(5, int(rows)))
        self._stream = MirrorStream(self._screen)

    def can_extend(self, size: int) -> bool:
        """Whether a file of ``size`` bytes continues this screen cheaply: it
        did not shrink, and the addition stays inside the budget."""
        return 0 <= size - self.offset <= self._budget - self._added

    def extend(self, start: int, raw: bytes, stamp: Stamp) -> List[str]:
        """Feed ``raw``, read from file offset ``start``, and return the screen.

        ``start`` may lie before :attr:`offset` when another poll fed part of
        the same bytes meanwhile; that part is skipped.
        """
        fresh = raw[self.offset - start:]
        if self.stamp is not None:
            self._added += len(fresh)
        self.offset += len(fresh)
        self._feed(self._decoder.decode(fresh))
        self.stamp = stamp
        return self.lines

    def _feed(self, text: str) -> None:
        text = self._held + text
        self._held = ""
        if os.linesep != "\n":
            # The writer's text mode put a "\r" before every "\n". One at the
            # very end may be the first half of that pair: keep it for the next feed.
            if text.endswith("\r"):
                text, self._held = text[:-1], "\r"
            text = text.replace(os.linesep, "\n")
        if self._skip_line:
            _, newline, text = text.partition("\n")
            self._skip_line = not newline
        if text or self.stamp is None:
            self._stream.feed(text)
            self.lines = [line.rstrip() for line in self._screen.display]

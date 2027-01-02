"""Which lines of a Claude transcript a rewind left behind.

Claude Code's log is append-only. A rewind (Esc Esc, or ``/rewind``) writes
nothing by itself; the next prompt is appended with a ``parentUuid`` naming the
entry the conversation went back to, or ``null`` when it went back to the
start, and the removed turns stay in the file between the two.

A parent that is not the line before is ordinary in this log (parallel tool
calls, hooks, a remote-control line written late), so a line counts as a
rewind only when all three hold, a rule checked against 40,000 local logs:

- it is a ``user`` line that is not a tool result,
- the stretch it skips holds a prompt, since a rewind always goes back to
  before one,
- nothing written after it descends from that stretch.
"""

from __future__ import annotations

from pathlib import Path
from typing import List, NamedTuple, Optional, Set, Tuple

from src.session_view.reading.transcript_lines import read_lines_before
from src.transcript_flavors._shared import Line, parse_line

# How far back a rewind's target is looked for. One further away is not found
# and its turns stay in view, which bounds what one read can cost.
SEEK_BYTES = 16 * 1024 * 1024
_SEEK_STEP_BYTES = 1024 * 1024


class _Link(NamedTuple):
    """One main-chain line's place in the conversation tree."""

    uuid: str
    parent: Optional[str]
    from_user: bool  # a user line that is no tool result: what can follow a rewind
    prompt: bool     # the same, and not ``isMeta``: what a rewind goes back to


def _link(raw: str) -> Optional[_Link]:
    """The line's link, or None for metadata and a sub-agent's own traffic."""
    obj = parse_line(raw)
    if obj is None or not isinstance(obj.get("uuid"), str) or "parentUuid" not in obj or obj.get("isSidechain"):
        return None
    msg = obj.get("message") if isinstance(obj.get("message"), dict) else {}
    content = msg.get("content")
    result = isinstance(content, list) and any(
        isinstance(b, dict) and b.get("type") == "tool_result" for b in content
    )
    from_user = obj.get("type") == "user" and not result
    return _Link(obj["uuid"], obj["parentUuid"], from_user, from_user and obj.get("isMeta") is not True)


class ActiveBranch:
    """Drops abandoned lines from a transcript read newest to oldest.

    Feed :meth:`keep` each window, newest window first. ``following`` is the
    line just after the first window, when there is one: it may be the prompt
    whose rewind abandoned the lines about to be read.
    """

    def __init__(self, path: Path, following: Optional[str] = None) -> None:
        self._path = path
        self._parents: Set[Optional[str]] = set()  # named by the lines kept so far
        # The oldest entry kept so far, while it is a user line whose
        # predecessor is still to be read: its link and its byte offset.
        self._open: Optional[Tuple[_Link, int]] = None
        self._landed: Optional[int] = None  # the earliest byte a rewind landed on
        link = _link(following) if following is not None else None
        if link is not None and link.from_user:
            self._open = (link, -1)

    def keep(self, lines: List[Line]) -> Tuple[List[Line], Optional[int]]:
        """``(lines still in the conversation, landed)``. ``landed`` is set
        when a rewind went back to before this window: the offset the kept
        conversation ends at, where the next older window must end too."""
        links = [_link(raw) for _, raw in lines]
        newer: List[Line] = []  # kept, from the newest rewind found here on
        end = len(lines)        # lines[:end] are older than that rewind's landing
        oldest = end            # index of the oldest entry kept so far
        i = end - 1
        while i >= 0:
            link = links[i]
            if link is None:
                i -= 1
                continue
            if self._open is not None and self._open[0].parent != link.uuid:
                landed = self._abandoned(lines, links, i)
                if landed is not None:
                    self._open = None
                    self._landed = landed if self._landed is None else min(self._landed, landed)
                    newer = lines[oldest:end] + newer
                    if landed < lines[0][0]:
                        return newer, landed
                    end = oldest = next(n for n, line in enumerate(lines) if line[0] >= landed)
                    i = end - 1
                    continue
            self._open = (link, lines[i][0]) if link.from_user else None
            self._parents.add(link.parent)
            oldest = i
            i -= 1
        return lines[:end] + newer, None

    def _abandoned(self, lines: List[Line], links: List[Optional[_Link]], newest: int) -> Optional[int]:
        """Where the open user line's rewind landed, or None when it is no
        rewind. ``lines[newest]`` is the last entry written before it."""
        assert self._open is not None
        parent = self._open[0].parent
        prompt = False
        for n in range(newest, -1, -1):
            link = links[n]
            if link is None:
                continue
            if link.uuid == parent:
                return lines[n + 1][0] if prompt else None
            if link.uuid in self._parents:
                return None
            prompt = prompt or link.prompt
        return self._seek(parent, prompt, lines[0][0])

    def _seek(self, parent: Optional[str], prompt: bool, end: int) -> Optional[int]:
        """:meth:`_abandoned`, continued in the file before byte ``end``."""
        floor = max(0, end - SEEK_BYTES)
        step = _SEEK_STEP_BYTES
        while end > floor and not (parent is None and prompt):
            older, oldest = read_lines_before(self._path, max(floor, end - step), end)
            if oldest is None:
                if end - step <= floor:
                    return None
                step *= 2  # one line wider than the step
                continue
            after = end
            for offset, raw in reversed(older):
                link = _link(raw)
                if link is not None:
                    if link.uuid == parent:
                        return after if prompt else None
                    if link.uuid in self._parents:
                        return None
                    prompt = prompt or link.prompt
                after = offset
            end = oldest
        # A null parent is the start of the file, which no entry names.
        return 0 if parent is None and prompt else None

    def landed_before(self, after: int, size_seen: Optional[int], window: int) -> bool:
        """Did a rewind abandon lines from before byte ``after``, where the
        lines fed so far begin? For a live read whose caller has already drawn
        them. When the read opens on a user line the caller has not seen, the
        entry before it lies outside the read, so up to ``window`` bytes before
        ``after`` are looked at; one it has seen was judged when it was new,
        and judging it again would answer the same on every tick.
        """
        if self._open is not None and size_seen is not None and self._open[1] >= size_seen:
            older, _ = read_lines_before(self._path, max(0, after - window), after)
            if older:
                self.keep(older)
        return self._landed is not None and self._landed < after

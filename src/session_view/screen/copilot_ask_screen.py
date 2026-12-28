"""Copilot's ``ask_user`` form on the live terminal screen: what one field shows,
and the next write that brings it to an answer.

The form as Copilot CLI 1.0.117 draws it (one tab per field when there are
several)::

     Copilot needs information.
     Plan lunch
     [Dish]  Sides   Notes
     Dish:
     ❯ Pizza
       Soup
       Other (type your answer)
     ↑/↓ select · enter accept · tab next · ctrl+d decline · esc cancel

- Every choice list ends in an "Other" row. With the cursor on it a text box
  opens below the hint line.
- A digit does nothing. Ctrl+N / Ctrl+P walk the cursor and stop at both ends;
  several in one write all count. The cursor starts on the default, which a
  single-choice list marks with a ``✓`` in the cursor's column once the cursor
  has left it.
- Space toggles a multi-choice row (``✓`` / ``•``) and defaults start ticked.
  The Other box's text is part of a multi-choice answer even when the cursor
  has left its row, where it is out of sight.
- Enter accepts the field and moves to the next; on the last it submits.
- Ctrl+U empties a text box. ``@``, ``/`` and ``!`` are plain text in it. A box
  shows four rows, so of a long answer only the end is on screen.
- ``\\n`` in the box is a new line, not Enter, and a 3,000-character write
  arrives whole (1.0.129).

Probed on 1.0.121:

- A list that does not fit the terminal is a window of lines, with no scroll
  mark: the first page, or the lines ending on the cursor's row. A row may be
  cut at either end, and the window can be a single row.
- A question too long for the screen pushes the heading and its own first lines
  off the top; its end stays above the field.

Probed on 1.0.125:

- A short terminal shows only the first line of a wrapped option, the cursor's
  own row included.
- A question too long for its share of the screen is clipped above the field
  (``↓ 3 more lines below · pgdn to scroll``).

Nothing is assumed about where the cursor or the ticks are: each write is
worked out from the screen, a row scrolled out of sight is walked to before its
tick counts as known, and Enter follows only once the screen has shown the
answer. A screen that does not plainly show the field reads as ``None``.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, replace
from typing import FrozenSet, List, Optional

from src.session_view.screen.copilot_ask import (
    MULTI,
    NUMBER,
    SINGLE,
    TEXT,
    AskField,
    AskForm,
    Target,
    squash,
)

CURSOR_DOWN = "\x0e"
CURSOR_UP = "\x10"
CLEAR_BOX = "\x15"
TOGGLE = " "
ENTER = "\r"

_ANCHOR = "Copilot needs information."
_FOOTER = "enter accept"
_PLACEHOLDER = squash("Type your answer...")
_ROW_RE = re.compile(r"^ (❯|✓| ) (\S.*)$")
_TICK_RE = re.compile(r"^([✓•])\s+(.*)$")
_OTHER = squash("Other (type your answer")
# A visible end shorter than this is too little to recognise a long answer, or
# a long question, by.
_TAIL_MIN = 40


@dataclass(frozen=True)
class Screen:
    """One field as the terminal shows it: the cursor's row (the Other row is
    ``len(labels)``), the ticked rows, the text box's visible text without
    whitespace (``None``: no box on screen), and the rows scrolled out of
    sight."""

    cursor: Optional[int] = None
    ticked: FrozenSet[int] = frozenset()
    box: Optional[str] = None
    unseen: FrozenSet[int] = frozenset()


def remember(known: Screen, now: Screen) -> Screen:
    """``now``, keeping what ``known`` saw of the rows ``now`` has scrolled out
    of sight."""
    return Screen(cursor=now.cursor, box=now.box,
                  ticked=now.ticked | (known.ticked & now.unseen),
                  unseen=known.unseen & now.unseen)


def glimpse(lines: List[str]) -> str:
    """What of the form a screen that would not read does show, for the log:
    never its text, which may hold the answer."""
    heading = any(line.strip() == _ANCHOR for line in lines)
    hint = any(_FOOTER in _hint(lines, i) for i in range(len(lines)))
    return f"{len(lines)} lines, heading {'on' if heading else 'off'}, hint {'on' if hint else 'off'}"


def read_form(lines: List[str], form: AskForm, index: int) -> Optional[Screen]:
    """Field ``index`` as the screen shows it, or ``None`` when the screen does
    not plainly show that field: another field's tab, a scrolled timeline, a
    list without its cursor, or no form at all. Without the form's heading, the
    end of its own question must be on screen."""
    anchors = [i for i, line in enumerate(lines) if line.strip() == _ANCHOR]
    body = [line.rstrip() for line in lines[anchors[-1] + 1 if anchors else 0:]]
    foot = next((i for i in range(len(body)) if _FOOTER in _hint(body, i)), None)
    if foot is None:
        return None
    f, top = form.fields[index], body[:foot]
    shown = squash("".join(top))
    if not anchors:
        asked = squash(form.message)
        if len(asked) < _TAIL_MIN or asked[-_TAIL_MIN:] not in shown:
            return None
    if len(form.fields) > 1 and f"[{squash(f.title)}]" not in shown:
        return None
    if f.kind in (TEXT, NUMBER):
        box = _box(top)
        return Screen(box=box) if box is not None and squash(f.title) in shown else None
    return _read_rows(f, top, body[foot:])


def _hint(body: List[str], i: int) -> str:
    """Row ``i`` joined with the next when it starts the form's hint line,
    which wraps on a narrow terminal; otherwise ``""``."""
    if body[i].lstrip().startswith(("↑/↓", _FOOTER)):
        return " ".join(line.strip() for line in body[i:i + 2])
    return ""


def _is_rule(line: str) -> bool:
    text = line.strip()
    return len(text) > 3 and set(text) == {"─"}


def _box(lines: List[str]) -> Optional[str]:
    """The text of the first ``❯`` line between two rules."""
    for i in range(1, len(lines)):
        if not lines[i].strip().startswith("❯") or not _is_rule(lines[i - 1]):
            continue
        held = [lines[i].strip()[1:]]
        for below in lines[i + 1:]:
            if _is_rule(below):
                text = squash("".join(held))
                return "" if text == _PLACEHOLDER else text
            held.append(below)
    return None


def _rows_of(top: List[str], title: str) -> List[List[str]]:
    """The list rows under the field's title line, as ``[cursor mark, text]``;
    none without that line. What is above it is the question, whose own
    indented lines look like rows."""
    heading = squash(title) + ":"
    above, start = "", None
    for i, line in enumerate(top):
        above += squash(line)
        if above.endswith(heading):
            start = i + 1
    rows: List[List[str]] = []
    for line in top[start:] if start is not None else []:
        m = _ROW_RE.match(line)
        if m is not None:
            rows.append([m.group(1), m.group(2)])
        elif rows:
            rows[-1][1] += line     # a long label's wrapped rest
    return rows


def _row_ticked(f: AskField, row: int, mark: str, text: str, cut: bool) -> Optional[bool]:
    """Whether a screen row that is option ``row`` is ticked; ``None`` when it
    is not that option. ``cut``: the window may end part-way through it. A cut
    cursor row counts only when its text can be no other option, since Enter
    takes the row it is read as."""
    ticked = False
    if f.kind == MULTI:
        m = _TICK_RE.match(text)
        if m is None:
            return None
        ticked, text = m.group(1) == "✓", m.group(2)
    seen = squash(text)
    cut = cut and bool(seen)
    if cut and mark == "❯" and sum(squash(x).startswith(seen) for x in f.labels) > 1:
        return None
    if row == len(f.labels):
        same = seen.startswith(_OTHER) or (cut and _OTHER.startswith(seen))
    else:
        label = squash(f.labels[row])
        same = seen == label or (cut and label.startswith(seen))
    return ticked if same else None


def _window(f: AskField, rows: List[List[str]], first: int) -> Optional[Screen]:
    """``rows`` read as the options from ``first`` on, or ``None``."""
    cursors, ticked = [], set()
    for i, (mark, text) in enumerate(rows):
        tick = _row_ticked(f, first + i, mark, text, cut=i == len(rows) - 1)
        if tick is None:
            return None
        if tick:
            ticked.add(first + i)
        if mark == "❯":
            cursors.append(first + i)
    if len(cursors) != 1:
        return None
    unseen = frozenset(range(len(f.labels) + 1)) - frozenset(range(first, first + len(rows)))
    return Screen(cursor=cursors[0], ticked=frozenset(ticked), unseen=unseen)


def _read_rows(f: AskField, top: List[str], bottom: List[str]) -> Optional[Screen]:
    """The list as one unbroken run of the field's options."""
    count, rows = len(f.labels) + 1, _rows_of(top, f.title)
    tries = [(rows, first) for first in range(count - len(rows) + 1)] if rows else []
    if len(rows) > count:
        tries = [(rows[-count:], 0)]    # a description's indented lines sit above
    for run, first in tries:
        screen = _window(f, run, first)
        if screen is not None:
            return replace(screen, box=_box(bottom))
    return None


def _holds(box: Optional[str], text: str) -> bool:
    """Whether the box shows ``text``; of a long one only the end is visible,
    which after short last lines is only a few characters."""
    if box is None:
        return False
    want = squash(text)
    end = squash("".join(text.split("\n")[-3:]))
    return box == want or (bool(box) and len(box) >= min(_TAIL_MIN, len(end)) and want.endswith(box))


def _walk(at: int, to: int) -> str:
    return CURSOR_DOWN * (to - at) if to >= at else CURSOR_UP * (at - to)


def _retype(screen: Screen, text: str) -> str:
    return (CLEAR_BOX if screen.box else "") + text


def box_settled(f: AskField, target: Target, screen: Screen) -> bool:
    """Whether a multi-choice field's Other box is on screen and holds what the
    answer wants (nothing, when the answer has no typed part)."""
    return (f.kind == MULTI and screen.cursor == len(f.labels)
            and _holds(screen.box, target.text or ""))


def next_write(f: AskField, target: Target, screen: Screen, settled: bool) -> Optional[str]:
    """The next write that brings the screen closer to ``target``, or ``None``
    when it shows exactly that and Enter may follow.

    ``settled``: the Other box of a multi-choice field was already seen holding
    what the answer wants (:func:`box_settled`).
    """
    text = target.text or ""
    if f.kind in (TEXT, NUMBER):
        return None if _holds(screen.box, text) else _retype(screen, text)
    cursor, other = screen.cursor or 0, len(f.labels)
    if f.kind == SINGLE:
        row = other if target.text is not None else next(iter(target.rows))
        if cursor != row:
            return _walk(cursor, row)
        return None if target.text is None or _holds(screen.box, text) else _retype(screen, text)
    wrong = sorted(((screen.ticked - {other}) ^ target.rows) - screen.unseen)
    if wrong:
        return _walk(cursor, wrong[0]) + TOGGLE
    hidden = screen.unseen - {other}
    if hidden:
        return _walk(cursor, max(hidden))   # the window then ends on that row
    if target.text is None and settled:
        return CURSOR_UP if cursor == other else None
    if cursor != other:
        return _walk(cursor, other)
    if not _holds(screen.box, text):
        return _retype(screen, text)
    return None if target.text is not None else CURSOR_UP

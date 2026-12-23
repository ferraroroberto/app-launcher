"""A session's context-window use, read off its terminal's footer.

Claude and Antigravity (``agy``) each paint it in their own way; both are
read here.

Nothing Claude Code writes to disk states how full a session's context
window is: the transcript's ``message.usage`` counts tokens but never names
the window size, so a percentage computed from it would be a guess. The one
place the real number shows is the fleet statusline Claude Code paints under
its prompt, from its own ``context_window.used_percentage``
(``fleet-config``'s ``statusline-command.ps1``)::

      27%c 10%s 79%w | opus | fleet-config (main)

``%c`` is the context window and ``%w`` the weekly usage, in that order,
each omitted when its value is null. Context use is null early in a session
and right after ``/compact``, so the footer then starts at ``%w``. Probed on live captures rendered at 120 and 46 columns:
the footer keeps its leading usage segment at both widths (the script puts
usage first so it survives a narrow PTY), and at 120 columns Claude Code may
print its own text on the same row to the right (``... 316677 tokens``).

Only the bottom-most statusline row counts: an older frame or a quoted
footer higher up says nothing about now. A footer without ``%c`` is "not
reported" rather than whatever an older row showed. If the statusline's
format changes, this reads nothing (the ring shows unknown), never a wrong
number.

The rendered screen can hold no statusline at all while the terminal still
shows one: it is rendered from the capture's last 96 KB, and a long turn
fills that with spinner repaints that never redraw the unchanged footer
(probed: the last footer paint sat 545 KB back). :func:`last_painted_percent`
reads it from the raw capture instead.

Antigravity paints its own figure on the divider under the prompt once its
``usageIndicators`` setting holds ``"context"`` (the launcher passes that per
session through ``--settings``, ``src.launching.flags``)::

    ──────────────────────────────── ctx 5% ──

agy computes it against its auto-compaction ceiling (``agy changelog``
1.5.30). agy is a differential full-screen TUI whose rendered tail wraps
that row unreliably, so :func:`last_agy_percent` reads the last paint from
the raw capture instead, at every width: probed at 120 and 46 columns.

Pure: the caller renders the screen (``src.session_view.screen.plan_picker.screen_lines``)
and reads the capture (``plan_picker.read_capture_tail``).
"""

from __future__ import annotations

import re
from typing import List, Optional, Tuple

# A statusline row: its first token is one of the usage figures. ``s`` is the
# retired 5-hour figure, still painted by a session started before the
# statusline dropped it, and it must still read as a footer rather than let
# an older row above it supply a stale ``%c``. The lookahead stops
# "5%status" or "12%cache" in ordinary text from reading as a footer.
_FOOTER_RE = re.compile(r"^\s*(\d{1,3})%([csw])(?![\w%])")


# The same figure as the script paints it, in its green / yellow / red. The
# colour escape is what tells a painted footer from "27%c" quoted in a reply.
_PAINT_RE = re.compile(r"\x1b\[3[123]m(\d{1,3})%c")


def read_footer(lines: List[str]) -> Tuple[bool, Optional[int]]:
    """``(on_screen, percent)`` for the bottom-most statusline: whether there
    is one, and its context-window percentage (``None``: it shows no ``%c``)."""
    for line in reversed(lines):
        m = _FOOTER_RE.match(line)
        if m:
            return True, int(m.group(1)) if m.group(2) == "c" else None
    return False, None


def last_painted_percent(raw: str) -> Optional[int]:
    """The last ``NN%c`` the statusline painted anywhere in ``raw`` PTY output."""
    painted = _PAINT_RE.findall(raw)
    return int(painted[-1]) if painted else None


# agy's divider figure as painted: a colour escape before " ctx ", another
# before the number. The escapes are what tell the divider from "ctx 5%"
# quoted in a reply.
_AGY_PAINT_RE = re.compile(r"\x1b\[[0-9;]*m ctx \x1b\[[0-9;]*m(\d{1,3})%")


def last_agy_percent(raw: str) -> Optional[int]:
    """The last ``ctx NN%`` agy painted on its divider in ``raw`` PTY output."""
    painted = _AGY_PAINT_RE.findall(raw)
    return int(painted[-1]) if painted else None

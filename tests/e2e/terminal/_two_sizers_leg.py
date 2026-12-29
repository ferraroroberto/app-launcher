"""Leg of ``test_overlay_phone_composer.py``: a phone's Terminal view stays
whole when a PC browser opens the same session.

A desktop browser's in-page terminal sizes the shared PTY. A full-screen agent
then draws for that width, and the phone, still on its narrow grid, shows
scattered fragments while the PC renders fully. The phone has to take its size
back, and so does a PC that comes back to the terminal after the phone.
The stub child's ``/fullscreen`` frame names the size it was drawn for in every
row, so a grid that disagrees with the PTY reads as wrong rows.
"""

from __future__ import annotations

import pytest
from playwright.sync_api import Browser, Error, Page, expect

from tests.e2e.fixtures.ui import (
    RECORD_RESIZE_FRAMES,
    open_session_row,
    stub_session_mirror,
)
from tests.e2e.fixtures.waits import OVERLAY_OPEN_MS

# One sessions poll (5 s) notices the foreign size, then the agent repaints.
_RECLAIM_MS = 15000

# Init script: the page's one terminal, caught as xterm defines its global, so
# the bundled page needs no module import.
_CAPTURE = """(() => {
  let Terminal;
  Object.defineProperty(window, 'Terminal', {
    configurable: true,
    get: () => Terminal,
    set: (Real) => {
      Terminal = class extends Real {
        constructor(options) { super(options); window.__xterm = this; }
      };
    },
  });
})();"""

# Every visible row of the grid is the agent's row for exactly this grid.
_WHOLE = """() => {
  const t = window.__xterm;
  if (!t) return false;
  const b = t.buffer.active;
  for (let i = 0; i < t.rows; i++) {
    const line = b.getLine(b.viewportY + i);
    const want = 'row ' + String(i + 1).padStart(2, '0') + ' of ' + t.rows + 'x' + t.cols;
    if (!line || !line.translateToString(true).startsWith(want)) return false;
  }
  return true;
}"""

_ROWS = """(count) => {
  const b = window.__xterm.buffer.active;
  return Array.from({ length: count },
    (_, i) => b.getLine(b.viewportY + i).translateToString(true).trimEnd());
}"""

_GRID = "() => ({ rows: window.__xterm.rows, cols: window.__xterm.cols })"

_SENT = "window.__resizeFrames.length"

# A headless page cannot be backgrounded, so the tab says it was.
_SET_HIDDEN = """(hidden) => {
  Object.defineProperty(document, 'hidden', { configurable: true, get: () => hidden });
  document.dispatchEvent(new Event('visibilitychange'));
}"""

# Init script: the open view's poll re-arms once its read of the row is applied.
# Other code reads the same list, so counting responses would not say it ran.
# `__fastRowPoll` arms it at 1.5 s instead of 5 s, so the "nothing else was sent"
# waits do not wait out real polls. A second read still lands past the app's 1 s
# SIZE_APPLY_MS, and two reads at either spacing fall inside its 30 s reclaim
# cooldown, so neither hides a resend.
_COUNT_ROW_READS = """(() => {
  window.__rowReads = 0;
  const arm = window.setTimeout;
  window.setTimeout = function (fn, ms, ...rest) {
    if (fn && fn.pollSource && fn.pollSource.includes('reclaimPtySize')) {
      window.__rowReads += 1;
      if (window.__fastRowPoll) ms = Math.min(ms, 1500);
    }
    return arm.call(this, fn, ms, ...rest);
  };
})();"""


def _open_terminal(page: Page, base_url: str, sid: str) -> None:
    stub_session_mirror(page)
    page.add_init_script(_CAPTURE)
    page.goto(base_url, wait_until="domcontentloaded")
    row = page.locator(f'#sessionsList li.session-item[data-session-id="{sid}"]')
    open_session_row(page, row, "terminal")
    expect(page.locator("#terminalHost .xterm-screen")).to_be_visible(
        timeout=OVERLAY_OPEN_MS
    )


def _expect_whole(page: Page, what: str) -> None:
    try:
        page.wait_for_function(_WHOLE, timeout=_RECLAIM_MS)
    except Error:
        grid = page.evaluate(_GRID)
        pytest.fail(f"{what}: grid {grid} shows {page.evaluate(_ROWS, grid['rows'])}")


def _two_reads(page: Page) -> None:
    """Two more applied reads of the row: the second a poll after the first."""
    page.wait_for_function(
        "(done) => window.__rowReads >= done + 2",
        arg=page.evaluate("window.__rowReads"), timeout=_RECLAIM_MS,
    )


def _expect_one_resize(page: Page, show, grid: dict, what: str) -> None:
    """``show`` brings this device's terminal to the front: it takes the PTY."""
    sent = page.evaluate(_SENT)
    show()
    try:
        page.wait_for_function(
            f"(sent) => {_SENT} > sent", arg=sent, timeout=_RECLAIM_MS
        )
    except Error:
        pytest.fail(f"{what}: it never sent its size, grid {page.evaluate(_GRID)}")
    _expect_whole(page, what)
    assert page.evaluate(_GRID) == grid, f"{what}: the terminal does not fill its box"
    # The switch was one frame, not a loop.
    _two_reads(page)
    assert page.evaluate(_SENT) == sent + 1, (
        f"{what}: {page.evaluate('window.__resizeFrames')}"
    )


def _switching_devices(phone: Page, desktop: Page, grid: dict, pc_grid: dict) -> None:
    def to_terminal(page: Page):
        return lambda: page.locator("#sessionModeTerminal").click()

    # A PC that is only watching leaves the phone's size alone. Asked before it
    # ever took the size, so no cooldown can stand in for the rule.
    _two_reads(desktop)
    assert desktop.evaluate(_SENT) == 1, "the watching PC resized the PTY"

    # The phone is put away (its Chat pane never sizes the PTY).
    phone.locator("#sessionModeChat").click()
    desktop.locator("#sessionModeChat").click()
    _expect_one_resize(desktop, to_terminal(desktop), pc_grid, "phone then desktop")

    _expect_one_resize(phone, to_terminal(phone), grid, "desktop then phone")

    phone.locator("#sessionModeChat").click()
    desktop.evaluate(_SET_HIDDEN, True)
    _expect_one_resize(
        desktop, lambda: desktop.evaluate(_SET_HIDDEN, False), pc_grid,
        "the PC tab becoming visible",
    )


# At the tail: xterm shows its last row, and the scroll area it keeps for the
# scrollbar spans the whole buffer and sits at its end. A scroll area sized
# while the box was short stays short when the box grows back, so a touch on it
# would jump the view up the buffer.
_AT_TAIL = """() => {
  const t = window.__xterm, b = t.buffer.active;
  const vp = document.querySelector('#terminalHost .xterm-viewport');
  const cell = document.querySelector('#terminalHost .xterm-screen')
    .getBoundingClientRect().height / t.rows;
  return b.viewportY >= b.baseY
    && vp.scrollTop + vp.clientHeight >= vp.scrollHeight - 1
    && vp.scrollHeight - vp.clientHeight >= (b.baseY - 2) * cell;
}"""

_POSITION = """() => {
  const b = window.__xterm.buffer.active;
  const vp = document.querySelector('#terminalHost .xterm-viewport');
  return {
    viewportY: b.viewportY, baseY: b.baseY,
    scrollTop: vp.scrollTop, scrollHeight: vp.scrollHeight, clientHeight: vp.clientHeight,
  };
}"""


def _short_box_round_trip(page: Page, short: dict, full: dict, what: str) -> None:
    """The box shrinks, the pane goes to Chat and back, then the box grows back."""
    sent = page.evaluate(_SENT)
    page.set_viewport_size(short)
    page.locator("#sessionModeChat").click()
    page.locator("#sessionModeTerminal").click()
    page.set_viewport_size(full)
    _two_reads(page)
    assert page.evaluate(_SENT) == sent, f"{what} resized the PTY"


def _expect_tail(page: Page, what: str) -> None:
    try:
        page.wait_for_function(_AT_TAIL, timeout=3000)
    except Error:
        pytest.fail(f"{what}: left off the tail {page.evaluate(_POSITION)}")


def _leg_stays_at_the_tail_through_a_pane_switch(page: Page) -> None:
    """A full-screen terminal shown again in a short box only pans. When the box
    grows back a view at the tail is still at it, and one scrolled up stays."""
    full = dict(page.viewport_size)
    landscape = {"width": full["height"], "height": full["width"]}
    keyboard = {"width": full["width"], "height": 480}
    for short, what in ((landscape, "landscape"), (keyboard, "keyboard")):
        page.evaluate("window.__xterm.scrollToBottom()")
        _expect_tail(page, f"{what}: before")
        _short_box_round_trip(page, short, full, what)
        _expect_tail(page, f"{what}, Chat, Terminal")

        page.evaluate("window.__xterm.scrollToTop()")
        _short_box_round_trip(page, short, full, what)
        pos = page.evaluate(_POSITION)
        assert 0 == pos["viewportY"] < pos["baseY"], (
            f"{what}: a view scrolled up was moved to {pos}"
        )


def leg_phone_terminal_survives_a_pc_browser_joining(
    page: Page, browser: Browser, base_url: str, sid: str
) -> None:
    """``page`` is a phone (coarse pointer). Run last: the stub stays full-screen."""
    page.add_init_script(RECORD_RESIZE_FRAMES)
    page.add_init_script(_COUNT_ROW_READS)
    page.set_viewport_size({"width": 390, "height": 760})
    _open_terminal(page, base_url, sid)
    page.locator("#terminalComposeBar .composer-input").fill("/fullscreen")
    page.locator("#terminalComposeBar .composer-send").click()
    _expect_whole(page, "phone alone")
    grid = page.evaluate(_GRID)
    sent = page.evaluate("window.__resizeFrames.length")

    pc = browser.new_context(ignore_https_errors=True, viewport={"width": 1600, "height": 900})
    try:
        desktop = pc.new_page()
        desktop.add_init_script(RECORD_RESIZE_FRAMES)
        desktop.add_init_script(_COUNT_ROW_READS)
        _open_terminal(desktop, base_url, sid)
        # The size it sends, not the 80x24 xterm opens with before its first fit.
        desktop.wait_for_function(_SENT, timeout=_RECLAIM_MS)
        pc_grid = desktop.evaluate("window.__resizeFrames[0]")
        assert pc_grid["cols"] > grid["cols"]
        # The phone's own size going out again is what says the PC's reached the
        # agent: before that its old, still whole frame would pass the check.
        try:
            page.wait_for_function(
                "(sent) => window.__resizeFrames.length > sent", arg=sent,
                timeout=_RECLAIM_MS,
            )
        except Error:
            pytest.fail(
                "the phone never took its size back: it shows "
                f"{page.evaluate(_ROWS, grid['rows'])}"
            )
        _expect_whole(page, "phone after a PC browser joined")
        assert page.evaluate(_GRID) == grid
        # The PC view shows the same frame, in the top of its larger grid.
        desktop.wait_for_function(
            "([want, count]) => window.__xterm.buffer.active"
            ".getLine(window.__xterm.buffer.active.viewportY + count - 1)"
            ".translateToString(true).startsWith(want)",
            arg=[f"row {grid['rows']:02d} of {grid['rows']}x{grid['cols']}", grid["rows"]],
            timeout=_RECLAIM_MS,
        )
        assert desktop.evaluate(_ROWS, grid["rows"]) == page.evaluate(_ROWS, grid["rows"])

        # The join above is the poll's own work and keeps its real spacing. From here
        # each switch reads at once and only the negative waits follow the poll.
        for joined in (page, desktop):
            joined.evaluate("window.__fastRowPoll = true")
        _switching_devices(page, desktop, grid, pc_grid)

        page.locator("#sessionModeChat").click()
        page.locator("#sessionModeTerminal").click()
        _expect_whole(page, "phone after Chat and back")
        page.locator("#terminalComposeBar .composer-input").fill(
            "\n".join(f"line {i}" for i in range(12))
        )
        _expect_whole(page, "phone with a grown composer")

        page.locator("#terminalComposeBar .composer-input").fill("")
        _leg_stays_at_the_tail_through_a_pane_switch(page)
    finally:
        pc.close()

"""Opening a session keeps the Code tab's header icon and title where they were.

The owner flips between the Code tab and a session many times a day. The
session view's bar used to start a different title (smaller, lighter, no icon
on a normal session, nothing in the header's place): now it carries an icon,
always (the Code glyph, or the chief's crown) and the name in the vendored
home-head's own type, so the switch changes only the words.

On a phone the session view covers the Code tab, so the icon and the title land
on the header's own coordinates (within 1px), though the tab is inset and the
view is full-bleed. On a desktop-width window the view either docks beside the
list or covers a page with the tab bar above it; there the glyph box and the
type match, and position is not comparable. Hermetic: the sessions fetch is
mocked before ``goto`` (#510).

A name too long for its box ends in "…" in the Sessions list and the session
header and can still be read whole: a mouse gets a popover on hover, a touch
screen a toast on tap, and a tap elsewhere on the row still opens the session.
A name that fits shows nothing extra.
"""
from __future__ import annotations

import pytest
from playwright.sync_api import Page, expect

from tests.e2e._geometry import apply_matrix_leg
from tests.e2e.code.test_coding_chief import _CHIEF_SESSION, _mock_sessions
from tests.e2e.fixtures.ui import open_session_row, stub_session_mirror
from tests.e2e.fixtures.waits import stable_eval

pytestmark = [pytest.mark.smoke, pytest.mark.iphone]

_PLAIN_SESSION = {
    "session_id": "s-work", "kind": "pty", "agent": "claude",
    "label": "", "project_dir": "<root>/demo",
    "name": "demo", "flags": "", "started_at": "2026-07-19T06:30:00Z",
    "alive": True, "rows": 40, "cols": 120,
    "live_title": "weekly recap", "prompt_title": "", "manual_title": "",
    "output_chars": 900,
}

# 390 is the phone and runs on the WebKit/iPhone projection, whose touch layout
# is the one the owner uses; the desktop widths run on Chromium. One node per
# projection walks every width, theme, session and mode (the suite's node budget).
_WIDTHS = {"webkit": (390,), "chromium": (1000, 1280)}
_TOL = 1.0

_MEASURE = """el => {
  const box = (n) => { const b = n.getBoundingClientRect();
    return {x: b.left, y: b.top, w: b.width, h: b.height}; };
  const walker = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
  let node = null;
  for (let n = walker.nextNode(); n; n = walker.nextNode()) {
    if (n.textContent.trim()) { node = n; break; }
  }
  if (!node) return null;
  const range = document.createRange();
  range.selectNodeContents(node);
  const glyph = el.querySelector('svg');
  if (!glyph) return null;
  const cs = getComputedStyle(node.parentElement);
  return {text: box(range), icon: box(glyph),
          font: [cs.fontFamily, cs.fontSize, cs.fontWeight, cs.color].join('|')};
}"""

_LONG = ("demo#52 Data model: real links between companies, offers, contacts, "
         "interviews and every follow-up that is still waiting for an answer")
_CLIPPED = "el => el.scrollWidth > el.clientWidth && getComputedStyle(el).textOverflow === 'ellipsis'"


def _near(a: float, b: float, what: str, leg: str) -> None:
    assert abs(a - b) <= _TOL, f"{what}: {a} vs the Code header's {b} on {leg}"


def _check_open_session(page: Page, want: dict, sid: str, mode: str, name: str, phone: bool) -> None:
    open_session_row(page, page.locator(f'#sessionsList li[data-session-id="{sid}"]'), mode)
    title = page.locator("#terminalTitle")
    expect(title.locator(".terminal-title-icon svg")).to_have_count(1)
    expect(title.locator(".terminal-title-crown")).to_have_count(1 if sid == "s-chief" else 0)
    got = stable_eval(title, _MEASURE)
    assert got, f"the session title must measure on {name}"

    assert got["font"] == want["font"], f"title type on {name}"
    _near(got["icon"]["w"], want["icon"]["w"], "icon width", name)
    _near(got["icon"]["h"], want["icon"]["h"], "icon height", name)
    _near(got["text"]["h"], want["text"]["h"], "title height", name)
    if phone:
        for part in ("icon", "text"):
            for axis in ("x", "y"):
                _near(got[part][axis], want[part][axis], f"{part} {axis}", name)
        # The controls' row did not move to make room: Back still sits in the
        # row under the title's 52px row.
        back = stable_eval(
            page.locator("#terminalBack"),
            "el => { const b = el.getBoundingClientRect(); return b.top + b.height / 2; }")
        _near(back, 52 + 22, "Back's centre", name)
    page.locator("#terminalBack").click()
    expect(page.locator("#terminalOverlay")).to_be_hidden()


def _check_shortened_name(page: Page, base_url: str, touch: bool) -> None:
    _mock_sessions(page, [
        dict(_PLAIN_SESSION, session_id="s-long", manual_title=_LONG),
        dict(_PLAIN_SESSION, session_id="s-short", manual_title="demo#1 short"),
    ])
    stub_session_mirror(page)
    page.goto(f"{base_url}/", wait_until="domcontentloaded")
    apply_matrix_leg(page, 390 if touch else 1000, "light")

    name = page.locator('#sessionsList li[data-session-id="s-long"] .name')
    short = page.locator('#sessionsList li[data-session-id="s-short"] .name')
    popover, toast = page.locator(".name-popover"), page.locator("#toast")
    overlay = page.locator("#terminalOverlay")
    expect(name).to_have_text(_LONG)
    expect(name).to_be_visible()
    assert stable_eval(name, _CLIPPED), "the long name must end in an ellipsis"
    expect(page.get_by_role("button", name=f"Open {_LONG}")).to_have_count(1)

    def reveal(target) -> None:
        if touch:
            target.tap()
            expect(toast).to_have_text(_LONG)
            expect(popover).to_be_hidden()
        else:
            target.hover()
            expect(popover).to_be_visible()
            expect(popover).to_have_text(_LONG)
            page.mouse.move(0, 0)
            expect(popover).to_be_hidden()

    reveal(name)
    expect(overlay).to_be_hidden()

    if not touch:
        short.hover()
        expect(popover).to_be_hidden()
    short.click()  # a name that fits is part of the row
    expect(overlay).to_be_visible()
    page.locator("#terminalBack").click()
    expect(overlay).to_be_hidden()

    page.locator('#sessionsList li[data-session-id="s-long"] .action-row-meta').click()
    expect(overlay).to_be_visible()
    header = page.locator("#terminalTitle .terminal-title-text")
    expect(header).to_have_text(_LONG)
    assert stable_eval(header, _CLIPPED), "the header name must end in an ellipsis"
    if touch:
        page.evaluate("() => { document.getElementById('toast').hidden = true; }")
    reveal(header)


def test_session_bar_title_lands_on_the_code_header(
    authed_page: Page, base_url: str, browser_name: str,
) -> None:
    phone = browser_name == "webkit"
    _mock_sessions(authed_page, [_CHIEF_SESSION, _PLAIN_SESSION])
    stub_session_mirror(authed_page)
    authed_page.goto(f"{base_url}/", wait_until="domcontentloaded")
    head = authed_page.locator("#paneClaude .home-title")
    for width in _WIDTHS[browser_name]:
        for theme in ("light", "dark"):
            apply_matrix_leg(authed_page, width, theme)
            expect(head).to_be_visible()
            want = stable_eval(head, _MEASURE)
            assert want, "the Code header must measure"
            for sid in ("s-work", "s-chief"):
                for mode in ("terminal", "chat"):
                    _check_open_session(
                        authed_page, want, sid, mode,
                        f"{width}px-{theme} {sid} {mode}", phone)
    _check_shortened_name(authed_page, base_url, phone)

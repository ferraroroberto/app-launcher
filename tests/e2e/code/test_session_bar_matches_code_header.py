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
"""
from __future__ import annotations

import pytest
from playwright.sync_api import Page, expect

from tests.e2e._geometry import apply_matrix_leg, matrix_id
from tests.e2e.code.test_coding_chief import _CHIEF_SESSION, _mock_sessions
from tests.e2e.fixtures.ui import open_session_row, stub_session_mirror
from tests.e2e.fixtures.waits import stable_eval

pytestmark = [pytest.mark.smoke, pytest.mark.iphone]

_PLAIN_SESSION = {
    "session_id": "s-work", "kind": "pty", "agent": "claude",
    "label": "", "project_dir": "E:/automation/life-os",
    "name": "life-os", "flags": "", "started_at": "2026-07-19T06:30:00Z",
    "alive": True, "rows": 40, "cols": 120,
    "live_title": "weekly recap", "prompt_title": "", "manual_title": "",
    "output_chars": 900,
}

# (width, theme). 390 is the phone and runs on the WebKit/iPhone projection,
# whose touch layout is the one the owner uses; the desktop widths run on Chromium.
_LEGS = [(390, "light"), (390, "dark"), (1000, "light"), (1280, "dark")]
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


def _near(a: float, b: float, what: str, leg: str) -> None:
    assert abs(a - b) <= _TOL, f"{what}: {a} vs the Code header's {b} on {leg}"


@pytest.mark.parametrize("leg", _LEGS, ids=matrix_id)
@pytest.mark.parametrize("sid", ["s-work", "s-chief"])
@pytest.mark.parametrize("mode", ["terminal", "chat"])
def test_session_bar_title_lands_on_the_code_header(
    authed_page: Page, base_url: str, browser_name: str,
    leg: tuple[int, str], sid: str, mode: str,
) -> None:
    width, theme = leg
    phone = width == 390
    if phone != (browser_name == "webkit"):
        pytest.skip("the phone leg runs on WebKit/iPhone, the desktop legs on Chromium")
    _mock_sessions(authed_page, [_CHIEF_SESSION, _PLAIN_SESSION])
    stub_session_mirror(authed_page)
    authed_page.goto(f"{base_url}/", wait_until="domcontentloaded")
    apply_matrix_leg(authed_page, width, theme)
    head = authed_page.locator("#paneClaude .home-title")
    expect(head).to_be_visible()
    want = stable_eval(head, _MEASURE)

    open_session_row(authed_page, authed_page.locator(
        f'#sessionsList li[data-session-id="{sid}"]'), mode)
    title = authed_page.locator("#terminalTitle")
    expect(title.locator(".terminal-title-icon svg")).to_have_count(1)
    expect(title.locator(".terminal-title-crown")).to_have_count(
        1 if sid == "s-chief" else 0)
    got = stable_eval(title, _MEASURE)
    assert want and got, "the header and the session title must both measure"

    name = f"{width}px-{theme} {sid} {mode}"
    assert got["font"] == want["font"], f"title type on {name}"
    _near(got["icon"]["w"], want["icon"]["w"], "icon width", name)
    _near(got["icon"]["h"], want["icon"]["h"], "icon height", name)
    _near(got["text"]["h"], want["text"]["h"], "title height", name)
    if not phone:
        return
    for part in ("icon", "text"):
        for axis in ("x", "y"):
            _near(got[part][axis], want[part][axis], f"{part} {axis}", name)
    # The controls' row did not move to make room: Back still sits in the row
    # under the title's 52px row.
    back = stable_eval(authed_page.locator("#terminalBack"),
                       "el => { const b = el.getBoundingClientRect(); return b.top + b.height / 2; }")
    _near(back, 52 + 22, "Back's centre", name)

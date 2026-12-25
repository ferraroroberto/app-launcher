"""A polled list keeps the reader's scroll position across a refresh (#3410).

A renderer that empties its list before something reads layout collapses the
page, and the browser clamps the scroll offset for good. Every list is
route-mocked and the poll is jumped on the page's own clock. Names are
fictional.
"""

from __future__ import annotations

import json
import re

import pytest
from playwright.sync_api import Page, expect

from tests.e2e import _fake_clock
from tests.e2e.board.test_board_nav_badge import _session

pytestmark = [pytest.mark.smoke, pytest.mark.iphone]

_VIEWPORTS = ({"width": 390, "height": 740}, {"width": 1280, "height": 720})
_COUNT = 30
# tab, list rows, the poll's period and the read it runs
_VIEWS = (
    ("#tabClaude", "#sessionsList li[data-session-id]", 5000, "fetchSessions"),
    ("#tabApps", "#runningAppsList li", 4000, "fetchRunningApps"),
)

# The scroller is whatever actually scrolls the list: the document on the
# phone, ``main.app`` or the Apps tab's own column on the wide layout.
_SCROLL = """([selector, toEnd]) => {
  let box = document.querySelector(selector);
  while (box && !(box.scrollHeight > box.clientHeight + 1
      && /auto|scroll/.test(getComputedStyle(box).overflowY))) box = box.parentElement;
  box = box || document.scrollingElement;
  if (toEnd) box.scrollTop = box.scrollHeight;
  return Math.round(box.scrollTop);
}"""


def _serve(page: Page, pattern: str, body) -> None:
    page.route(re.compile(pattern), lambda route: route.fulfill(
        status=200, content_type="application/json", body=json.dumps(body())))


def _sessions(tick: dict) -> dict:
    rows = [_session("s%02d" % i, "claude_turn", "working",
                     manual_title="Fictional session %02d" % i) for i in range(_COUNT)]
    rows[-1]["manual_title"] = "Poll %d" % tick["n"]
    return {"sessions": rows}


def _running(tick: dict) -> dict:
    rows = [{"app_id": "a%02d" % i, "name": "Fictional app %02d" % i, "kind": "webapp",
             "pid": 100 + i, "port": 9000 + i, "url": "http://example.invalid/",
             "started_at": 0, "this_pc_only": False} for i in range(_COUNT)]
    rows[-1]["name"] = "Poll %d" % tick["n"]
    return {"running": rows}


def test_scroll_position_holds_across_a_poll(authed_page: Page, base_url: str) -> None:
    page = authed_page
    tick = {"n": 0}
    _fake_clock.install(page)
    # Nothing else tall on the page: once a list empties the page no longer
    # scrolls, which is when the offset is lost for good.
    _serve(page, r".*/api/apps$", lambda: {"apps": []})
    _serve(page, r".*/api/claude-code/sessions$", lambda: _sessions(tick))
    _serve(page, r".*/api/apps/running$", lambda: _running(tick))
    page.goto(f"{base_url}/", wait_until="domcontentloaded")

    for viewport in _VIEWPORTS:
        page.set_viewport_size(viewport)
        for tab, rows, poll_ms, calls in _VIEWS:
            page.locator(tab).click()
            listed = page.locator(rows)
            expect(listed).to_have_count(_COUNT, timeout=10_000)
            # A collapsed card has no height, so it could not move the scroll.
            listed.first.evaluate(
                "li => { const card = li.closest('details'); if (card) card.open = true; }")
            expect(listed.first).to_be_visible()
            _fake_clock.wait_for_interval(page, poll_ms, calls)

            before = page.evaluate(_SCROLL, [rows, True])
            where = f"{calls} at {viewport['width']}px"
            assert before > 200, f"{where}: too short to scroll, the test proves nothing"
            tick["n"] += 1
            for _ in range(2):
                _fake_clock.jump_interval(page, poll_ms, calls)
            expect(listed.filter(has_text="Poll %d" % tick["n"])).to_have_count(1)
            assert page.evaluate(_SCROLL, [rows, False]) == before, where

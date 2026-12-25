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
from tests.e2e.board._chief_support import (
    _CHIEF_EXCHANGE,
    _board_payload,
    _mock_board,
    _open_board,
)
from tests.e2e.board.test_board_nav_badge import _session

pytestmark = [pytest.mark.smoke, pytest.mark.iphone]

_PHONE = {"width": 390, "height": 740}
_DESKTOP = {"width": 1280, "height": 720}
_COUNT = 30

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
    if tick["n"]:
        rows[-1]["manual_title"] = "Renamed by the poll"
    return {"sessions": rows}


def _running(tick: dict) -> dict:
    rows = [{"app_id": "a%02d" % i, "name": "Fictional app %02d" % i, "kind": "webapp",
             "pid": 100 + i, "port": 9000 + i, "url": "http://example.invalid/",
             "started_at": 0, "this_pc_only": False} for i in range(_COUNT)]
    if tick["n"]:
        rows[-1]["name"] = "Renamed by the poll"
    return {"running": rows}


@pytest.mark.parametrize("viewport", [_PHONE, _DESKTOP], ids=["phone", "desktop"])
@pytest.mark.parametrize(
    "tab, pattern, body, poll_ms, calls, rows",
    [
        (None, r".*/api/claude-code/sessions$", _sessions, 5000, "fetchSessions",
         "#sessionsList li[data-session-id]"),
        ("#tabApps", r".*/api/apps/running$", _running, 4000, "fetchRunningApps",
         "#runningAppsList li"),
    ],
    ids=["code-sessions", "apps-running"],
)
def test_scroll_position_holds_across_a_poll(
    authed_page: Page, base_url: str, viewport, tab, pattern, body, poll_ms, calls, rows
) -> None:
    page = authed_page
    tick = {"n": 0}
    page.set_viewport_size(viewport)
    _fake_clock.install(page)
    # Nothing else tall on the page: once the list empties it no longer
    # scrolls, which is when the offset is lost for good.
    _serve(page, r".*/api/apps$", lambda: {"apps": []})
    _serve(page, pattern, lambda: body(tick))
    page.goto(f"{base_url}/", wait_until="domcontentloaded")
    if tab:
        page.locator(tab).click()
    listed = page.locator(rows)
    expect(listed).to_have_count(_COUNT, timeout=10_000)
    # A collapsed card has no height, so it could not move the scroll.
    listed.first.evaluate("li => { const card = li.closest('details'); if (card) card.open = true; }")
    expect(listed.first).to_be_visible()
    _fake_clock.wait_for_interval(page, poll_ms, calls)

    before = page.evaluate(_SCROLL, [rows, True])
    assert before > 200, "the page is too short to scroll, the test proves nothing"

    tick["n"] = 1
    for _ in range(2):
        _fake_clock.jump_interval(page, poll_ms, calls)
    expect(listed.filter(has_text="Renamed by the poll")).to_have_count(1)
    assert page.evaluate(_SCROLL, [rows, False]) == before


def test_chief_exchange_poll_leaves_the_reader_where_they_are(
    authed_page: Page, base_url: str
) -> None:
    """The open chief drawer re-reads its exchange on a poll: a reader partway
    up a long reply stays there."""
    page = authed_page
    reply = "\n\n".join("Fictional paragraph %02d." % i for i in range(60))
    _fake_clock.install(page)
    _mock_board(page, _board_payload(with_chief=True))
    _serve(page, r".*/api/board/sessions/s-chief/exchange.*", lambda: {
        **_CHIEF_EXCHANGE, "assistant": {"text": reply, "timestamp": None}})
    _open_board(page, base_url)
    page.locator("li.board-item-chief button.board-card").click()
    box = page.locator(".board-drawer .board-exchange")
    expect(box).to_contain_text("Fictional paragraph 59.")
    box.evaluate("el => { el.scrollTop = 40; }")

    for _ in range(2):
        with page.expect_response(lambda r: r.url.endswith("/s-chief/exchange")):
            _fake_clock.jump_interval(page, 5000, "loadExchange")
    page.evaluate(
        "() => new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))")
    assert box.evaluate("el => Math.round(el.scrollTop)") == 40

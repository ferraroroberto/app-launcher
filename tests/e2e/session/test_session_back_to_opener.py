"""The session view's Back returns to the tab the view was opened from (#3549)."""

from __future__ import annotations

import json as _json
import re

import pytest
from playwright.sync_api import Page, expect

from tests.e2e.board._support import _mock_board, _mock_exchange, _open_board

pytestmark = pytest.mark.smoke

_ROWS = [
    {
        "session_id": f"s-{n}", "kind": "remote", "agent": "claude", "label": "",
        "name": "journal-daily", "manual_title": f"trial {n}", "live_title": "",
        "prompt_title": "", "shared_name": None, "alive": True, "state": "waiting",
        "age_seconds": 120, "conversations": [],
    }
    for n in range(14)
]


def _serve(page: Page, url: str, body: dict) -> None:
    page.route(re.compile(url), lambda route: route.fulfill(
        status=200, content_type="application/json", body=_json.dumps(body)))


def _mock(page: Page) -> None:
    _serve(page, r".*/api/claude-code/sessions$", {"sessions": _ROWS})
    _serve(page, r".*/api/skill-repo/live$", {"available": True, "sessions": _ROWS})


def _back_to(page: Page, name: str, tab: str) -> None:
    back = page.locator("#terminalBack")
    expect(back).to_have_attribute("aria-label", f"Back to {name}")
    back.click()
    expect(page.locator("#terminalOverlay")).to_be_hidden()
    expect(page.locator(tab)).to_have_attribute("aria-selected", "true")


@pytest.mark.iphone
@pytest.mark.parametrize("width", [390, 1280], ids=["phone", "desktop"])
def test_back_returns_to_the_opening_tab(
    authed_page: Page, base_url: str, width: int
) -> None:
    """Life comes back scrolled where it was, the Board and Code come back as
    themselves, and a link straight to a session falls back to Code."""
    page = authed_page
    page.set_viewport_size({"width": width, "height": 600})
    _mock(page)
    _mock_board(page)
    _mock_exchange(page)
    page.goto(f"{base_url}/", wait_until="domcontentloaded")

    page.locator("#tabLifeOS").click()
    row = page.locator("#lifeOsLiveList .action-row-main").nth(9)
    row.scroll_into_view_if_needed()
    position = "window.scrollY + document.querySelector('main.app').scrollTop"
    scrolled = page.evaluate(position)
    assert scrolled > 0
    row.click()
    expect(page.locator("#chatPane")).to_be_visible()
    _back_to(page, "Life", "#tabLifeOS")
    page.wait_for_function(f"y => Math.abs({position} - y) < 2", arg=scrolled)

    page.locator("#tabClaude").click()
    page.locator('#sessionsList li[data-session-id="s-1"] .action-row-main').click()
    _back_to(page, "Code", "#tabClaude")

    _open_board(page, base_url)
    page.locator('.board-list[data-col="your_turn"] li.board-item').first.locator(
        "button.board-card").click()
    page.locator(".board-open-chat").click()
    _back_to(page, "Board", "#tabBoard")

    # The page restores the Life tab; the link still has no opener.
    page.locator("#tabLifeOS").click()
    page.goto(f"{base_url}/?session=s-1", wait_until="domcontentloaded")
    expect(page.locator("#chatPane")).to_be_visible()
    _back_to(page, "Code", "#tabClaude")

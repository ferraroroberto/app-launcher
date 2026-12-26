"""Life tab e2e: the wide layout's list and conversation pane."""

from __future__ import annotations

import pytest
from playwright.sync_api import Page, expect

from tests.e2e._surface import surface
from tests.e2e.fixtures.ui import open_row_menu
from tests.e2e.fixtures.waits import stable_eval, wait_until
from tests.e2e.life_os._support import (
    _convo_rows,
    _mock_conversations,
    _mock_skills,
    _mock_transcript,
    _open_conversations,
)

pytestmark = pytest.mark.smoke

_LINK = "/?convo=journal-daily/2026-08-01-0900-ferry-booking.md"

_BOXES = """() => {
  const box = s => document.querySelector(s).getBoundingClientRect();
  const pane = box('#lifeOsConvoSheet'), list = box('#paneLifeOS'),
        resume = box('#lifeOsConvoSheetResume'), field = box('#lifeOsFilterInput');
  return { paneLeft: pane.left, listRight: list.right, paneBottom: pane.bottom,
           resumeBottom: resume.bottom, field: field.width, height: window.innerHeight };
}"""


def test_a_wide_window_shows_the_list_and_the_open_conversation_side_by_side(
    authed_page: Page, base_url: str
) -> None:
    page = authed_page
    page.set_viewport_size({"width": 1100, "height": 800})
    _mock_skills(page)
    _mock_conversations(page)
    _mock_transcript(page)
    _open_conversations(page, base_url)

    empty = page.locator("#convoDetailEmpty")
    pane = page.locator("#lifeOsConvoSheet")
    turns = page.locator("#lifeOsPaneList .tr-turn")
    selected = page.locator("#lifeOsConvoList .is-selected .action-row-title")
    expect(empty).to_be_visible()
    expect(empty).to_contain_text("No conversation selected")
    surface(page, "lifeos.split.empty")

    _convo_rows(page).nth(0).locator(".action-row-main").click()
    expect(pane).to_be_visible()
    expect(empty).to_be_hidden()
    expect(turns).to_have_count(2)
    expect(selected).to_have_text("booking the ferry")
    assert not stable_eval(pane, "d => d.matches(':modal')")
    m = page.evaluate(_BOXES)
    assert m["paneLeft"] >= m["listRight"] - 1, m
    assert 0 <= m["paneBottom"] - m["resumeBottom"] <= 32, m
    assert m["paneBottom"] <= m["height"] + 1, m
    # The list pane is phone-narrow here: the search box must survive its pills.
    assert m["field"] >= 24, m
    surface(page, "lifeos.split.selected")

    # The transcript is already on screen, so no menu offers to read it.
    page.locator("#lifeOsConvoSheetMenu").click()
    expect(open_row_menu(page).locator("[data-item=lifeos-convo-read]")).to_be_hidden()
    page.keyboard.press("Escape")
    expect(pane).to_be_visible()

    # The list stays live beside it: another row takes the pane.
    _convo_rows(page).nth(1).locator(".action-row-main").click()
    expect(page.locator("#lifeOsConvoSheetTitle")).to_have_text("an early trial run")
    expect(selected).to_have_text("an early trial run")

    # Under the breakpoint it is the modal sheet again, and back.
    page.set_viewport_size({"width": 1000, "height": 800})
    wait_until(page, lambda: pane.evaluate("d => d.open && d.matches(':modal')"), "the modal sheet")
    expect(page.locator("#lifeOsPaneList")).to_be_hidden()
    page.set_viewport_size({"width": 1100, "height": 800})
    wait_until(page, lambda: pane.evaluate("d => d.open && !d.matches(':modal')"), "the pane")

    page.locator("#lifeOsConvoSheetClose").click()
    expect(pane).to_be_hidden()
    expect(empty).to_be_visible()
    expect(selected).to_have_count(0)

    _convo_rows(page).nth(0).locator(".action-row-main").click()
    expect(pane).to_be_visible()
    page.locator("#tabJobs").click()
    expect(pane).to_be_hidden()


def test_a_conversation_link_opens_in_the_pane(authed_page: Page, base_url: str) -> None:
    page = authed_page
    page.set_viewport_size({"width": 1280, "height": 800})
    _mock_skills(page)
    _mock_conversations(page)
    _mock_transcript(page)
    page.goto(base_url + _LINK, wait_until="domcontentloaded")
    expect(page.locator("#lifeOsConvoSheetTitle")).to_have_text("booking the ferry", timeout=10_000)
    expect(page.locator("#lifeOsPaneList .tr-turn")).to_have_count(2)
    expect(page.locator("#lifeOsConvoViewer")).to_be_hidden()

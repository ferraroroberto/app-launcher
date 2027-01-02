"""Life OS tab e2e: the Live now group above the skills."""

from __future__ import annotations

import json as _json
import re

import pytest
from playwright.sync_api import Page, expect

from tests.e2e import _fake_clock
from tests.e2e._surface import surface
from tests.e2e.fixtures.ui import open_row_menu
from tests.e2e.fixtures.waits import flush_requests, wait_until
from tests.e2e.life_os._support import (
    _RESUMABLE_SID,
    _convo_rows,
    _mock_conversations,
    _mock_skills,
    _open_conversations,
    _open_life,
)
from tests.e2e.life_os.test_life_os_conversation_list import _SWIPE

pytestmark = pytest.mark.smoke


def _session(sid: str, skill: str, **extra) -> dict:
    return {
        "session_id": sid, "kind": "pty", "agent": "claude", "label": "", "name": skill,
        "manual_title": "", "live_title": "", "prompt_title": "", "shared_name": None,
        "state": "waiting", "age_seconds": 120, "conversations": [], **extra,
    }


def _mock_live(page: Page, sessions: list) -> None:
    page.route(
        re.compile(r".*/api/skill-repo/live$"),
        lambda route: route.fulfill(
            status=200, content_type="application/json",
            body=_json.dumps({"available": True, "sessions": sessions}),
        ),
    )


def _back_to(page: Page, name: str, tab: str) -> None:
    back = page.locator("#terminalBack")
    expect(back).to_have_attribute("aria-label", f"Back to {name}")
    back.click()
    expect(page.locator("#terminalOverlay")).to_be_hidden()
    expect(page.locator(tab)).to_have_attribute("aria-selected", "true")


def _back_returns_to_the_opener(page: Page, base_url: str) -> None:
    """#3549, on the desktop window and the phone: Life comes back scrolled
    where it was, Code as itself, and a link straight to a session goes to
    Code although the page restored the Life tab."""
    page.route(
        re.compile(r".*/api/claude-code/sessions$"),
        lambda route: route.fulfill(
            status=200, content_type="application/json",
            body=_json.dumps(
                {"sessions": [_session("s-new", "sparring-work", kind="remote")]}),
        ),
    )
    page.set_viewport_size({"width": page.viewport_size["width"], "height": 260})
    # The wide layout scrolls main.app, a phone the document.
    position = "window.scrollY + document.querySelector('main.app').scrollTop"
    row = page.locator("#lifeOsLiveList .action-row-main").last
    row.evaluate("e => e.scrollIntoView({block: 'center'})")
    scrolled = page.evaluate(position)
    assert scrolled > 0
    row.click()
    _back_to(page, "Life", "#tabLifeOS")
    page.wait_for_function(f"y => Math.abs({position} - y) < 2", arg=scrolled)

    page.locator("#tabClaude").click()
    page.locator('#sessionsList li[data-session-id="s-new"] .action-row-main').click()
    _back_to(page, "Code", "#tabClaude")

    page.locator("#tabLifeOS").click()
    page.goto(f"{base_url}/?session=s-new", wait_until="domcontentloaded")
    expect(page.locator("#chatPane")).to_be_visible()
    _back_to(page, "Code", "#tabClaude")


def _swipe(page: Page, index: int, dx: int) -> dict:
    return page.evaluate(_SWIPE, {
        "index": index, "dx": dx, "type": "touch",
        "rows": "#lifeOsLiveList .lifeos-live-row"})


def _a_live_row_swipes_to_pin_and_stop(page: Page, live: list) -> None:
    """#3552: left pins the saved conversation, or says why it can't; right stops."""
    pins, stops = [], []

    def _pin(route):
        body = _json.loads(route.request.post_data)
        pins.append(body)
        live[1]["pin"]["pinned"] = body["pinned"]
        route.fulfill(status=200, content_type="application/json", body="{}")

    def _stop(route):
        stops.append(route.request.url.split("/")[-2])
        route.fulfill(status=200, content_type="application/json", body="{}")

    page.route(re.compile(r".*/conversations/pin$"), _pin)
    page.route(
        re.compile(r".*/api/claude-code/sessions$"),
        lambda route: route.fulfill(
            status=200, content_type="application/json",
            body=_json.dumps({"sessions": [_session("s-named", "journal-daily")]})),
    )
    page.route(re.compile(r".*/api/claude-code/sessions/[^/]+/stop$"), _stop)

    assert _swipe(page, 0, -330) == {
        "side": "trailing", "label": "Not saved yet", "after": "trailing"}
    assert _swipe(page, 1, -330) == {"side": "trailing", "label": "Pin", "after": ""}
    wait_until(page, lambda: pins == [{"file": "trip.md", "pinned": True}], "the swiped pin")
    expect(page.locator("#lifeOsLiveList .action-row-swipe-pane[data-side=trailing]").nth(1)).to_have_text("Unpin")
    assert _swipe(page, 1, 330) == {"side": "leading", "label": "Quit", "after": ""}
    wait_until(page, lambda: stops == ["s-named"], "the swiped stop")


def _a_row_resting_open_holds_the_list(page: Page, live: list) -> None:
    """A session ending redraws the list under the group, but not while one of
    its rows rests open; the next poll after it closes draws."""
    rows = _convo_rows(page)
    out = page.evaluate(_SWIPE, {"index": 0, "dx": -100, "type": "touch"})
    assert out["after"] == "trailing", out
    ended = live[:]
    live.clear()
    with page.expect_response(re.compile(r".*/api/skill-repo/live$")):
        page.clock.run_for(6000)
    flush_requests(page)
    expect(rows).to_have_count(1)
    expect(rows.first).to_have_attribute("data-swipe", "trailing")
    page.locator("body").dispatch_event("pointerdown")
    _fake_clock.advance(page, 6000)
    expect(rows).not_to_have_count(1)
    live.extend(ended)
    _fake_clock.advance(page, 6000)
    expect(rows).to_have_count(1)


@pytest.mark.iphone
def test_live_sessions_lead_the_tab_and_leave_the_list(authed_page: Page, base_url: str) -> None:
    """One row per running session, named by its skill until it has a title,
    and its conversation is not listed a second time. Back from a row's view returns to its opener."""
    _mock_skills(authed_page)
    _mock_conversations(authed_page)
    live = [
        _session("s-new", "sparring-work", state="running", live_title="\u2733 Claude Code",
                 pin=None, pin_unknown=False),
        _session("s-named", "journal-daily", manual_title="Skills gap",
                 conversations=[_RESUMABLE_SID],
                 pin={"skill": "journal-daily", "file": "trip.md", "pinned": False}),
    ]
    _mock_live(authed_page, live)
    _fake_clock.install(authed_page)
    _open_life(authed_page, base_url)

    rows = authed_page.locator("#lifeOsLiveList .lifeos-live-row")
    expect(rows.locator(".action-row-title")).to_have_text(["sparring-work", "Skills gap"])
    expect(rows.locator(".action-row-meta")).to_have_text(
        ["Running \u00b7 2m", "Waiting for you \u00b7 2m \u00b7 journal-daily"])
    expect(authed_page.locator("#lifeOsSkillsHead")).to_be_visible()
    surface(authed_page, "lifeos.live")

    _a_live_row_swipes_to_pin_and_stop(authed_page, live)

    _open_conversations(authed_page, base_url)
    expect(rows).to_have_count(1)
    expect(_convo_rows(authed_page).locator(".action-row-title")).to_have_text(
        ["an early trial run"])

    _a_row_resting_open_holds_the_list(authed_page, live)

    _back_returns_to_the_opener(authed_page, base_url)


def test_the_group_says_what_it_knows_then_renames_and_opens(
    authed_page: Page, base_url: str
) -> None:
    """An unreadable host is said, nothing live hides the group, and a row's
    kebab renames its session while a tap opens its view."""
    live: dict = {"available": False, "sessions": []}
    sent: list = []
    _mock_skills(authed_page)
    authed_page.route(
        re.compile(r".*/api/skill-repo/live$"),
        lambda route: route.fulfill(
            status=200, content_type="application/json", body=_json.dumps(live)),
    )

    def _rename(route):
        sent.append(_json.loads(route.request.post_data))
        route.fulfill(status=200, content_type="application/json", body="{}")

    authed_page.route(re.compile(r".*/api/claude-code/sessions/s-named/rename$"), _rename)
    _open_life(authed_page, base_url)
    group = authed_page.locator("#lifeOsLiveGroup")
    expect(group).to_be_visible()
    expect(authed_page.locator("#lifeOsLiveUnknown")).to_have_text(
        "Couldn\u2019t check for running sessions.")

    # Coming back to the tab reads at once.
    live["available"] = True
    authed_page.locator("#tabClaude").click()
    authed_page.locator("#tabLifeOS").click()
    expect(group).to_be_hidden()
    expect(authed_page.locator("#lifeOsSkillsHead")).to_be_hidden()

    live["sessions"] = [_session("s-named", "journal-daily", kind="remote")]
    authed_page.locator("#tabClaude").click()
    authed_page.locator("#tabLifeOS").click()
    authed_page.locator("#lifeOsLiveList .action-row-kebab").click()
    surface(authed_page, "lifeos.live-menu")
    # Both swipe actions are in the menu too: a mouse never swipes.
    menu = open_row_menu(authed_page)
    expect(menu.locator("[data-item=lifeos-live-stop]")).to_be_enabled()
    expect(menu.locator("[data-item=lifeos-live-pin]")).to_be_visible()
    open_row_menu(authed_page).locator("[data-item=lifeos-live-rename]").click()
    field = authed_page.locator("#sessionRenameInput")
    expect(field).to_have_value("journal-daily")
    field.fill("LinkedIn announcement")
    field.press("Enter")
    expect(authed_page.locator("#sessionRenameDialog")).to_be_hidden()
    assert sent == [{"title": "LinkedIn announcement"}]

    authed_page.locator("#lifeOsLiveList .action-row-main").click()
    expect(authed_page.locator("#chatPane")).to_be_visible()

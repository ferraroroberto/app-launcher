"""Life OS tab e2e: the Live now group above the skills."""

from __future__ import annotations

import json as _json
import re

import pytest
from playwright.sync_api import Page, expect

from tests.e2e._surface import surface
from tests.e2e.fixtures.ui import open_row_menu
from tests.e2e.life_os._support import (
    _RESUMABLE_SID,
    _convo_rows,
    _mock_conversations,
    _mock_skills,
    _open_conversations,
    _open_life,
)

pytestmark = pytest.mark.smoke


def _session(sid: str, skill: str, **extra) -> dict:
    return {
        "session_id": sid, "kind": "pty", "agent": "claude", "label": "", "name": skill,
        "manual_title": "", "live_title": "", "prompt_title": "", "shared_name": None,
        "state": "waiting", "age_seconds": 120, "conversations": [], **extra,
    }


def _mock_live(page: Page, sessions: list, available: bool = True) -> None:
    page.route(
        re.compile(r".*/api/life-os/live$"),
        lambda route: route.fulfill(
            status=200, content_type="application/json",
            body=_json.dumps({"available": available, "sessions": sessions}),
        ),
    )


@pytest.mark.iphone
def test_live_sessions_lead_the_tab_and_leave_the_list(authed_page: Page, base_url: str) -> None:
    """One row per running session, named by its skill until it has a title,
    and its conversation is not listed a second time."""
    _mock_skills(authed_page)
    _mock_conversations(authed_page)
    _mock_live(authed_page, [
        _session("s-new", "sparring-work", state="running", live_title="\u2733 Claude Code"),
        _session("s-named", "journal-daily", manual_title="Skills gap",
                 conversations=[_RESUMABLE_SID]),
    ])
    _open_life(authed_page, base_url)

    rows = authed_page.locator("#lifeOsLiveList .lifeos-live-row")
    expect(rows.locator(".action-row-title")).to_have_text(["sparring-work", "Skills gap"])
    expect(rows.locator(".action-row-meta")).to_have_text(
        ["Running \u00b7 2m", "Waiting for you \u00b7 2m \u00b7 journal-daily"])
    expect(authed_page.locator("#lifeOsSkillsHead")).to_be_visible()
    surface(authed_page, "lifeos.live")

    _open_conversations(authed_page, base_url)
    expect(rows).to_have_count(1)
    expect(_convo_rows(authed_page).locator(".action-row-title")).to_have_text(
        ["an early trial run"])


def test_a_live_row_opens_its_session_on_code(authed_page: Page, base_url: str) -> None:
    _mock_skills(authed_page)
    _mock_live(authed_page, [_session("s-named", "journal-daily", kind="remote")])
    _open_life(authed_page, base_url)

    authed_page.locator("#lifeOsLiveList .action-row-main").click()
    expect(authed_page.locator("#tabClaude")).to_have_attribute("aria-selected", "true")
    expect(authed_page.locator("#chatPane")).to_be_visible()


def test_a_live_row_renames_its_session(authed_page: Page, base_url: str) -> None:
    sent: list = []
    _mock_skills(authed_page)
    _mock_live(authed_page, [_session("s-named", "journal-daily")])

    def _rename(route):
        sent.append(_json.loads(route.request.post_data))
        route.fulfill(status=200, content_type="application/json", body="{}")

    authed_page.route(re.compile(r".*/api/claude-code/sessions/s-named/rename$"), _rename)
    _open_life(authed_page, base_url)

    authed_page.locator("#lifeOsLiveList .action-row-kebab").click()
    surface(authed_page, "lifeos.live-menu")
    open_row_menu(authed_page).locator("[data-item=lifeos-live-rename]").click()
    field = authed_page.locator("#sessionRenameInput")
    expect(field).to_have_value("journal-daily")
    field.fill("LinkedIn announcement")
    field.press("Enter")
    expect(authed_page.locator("#sessionRenameDialog")).to_be_hidden()
    assert sent == [{"title": "LinkedIn announcement"}]


def test_an_unreadable_host_is_said_not_shown_as_nothing_live(
    authed_page: Page, base_url: str
) -> None:
    _mock_skills(authed_page)
    _mock_live(authed_page, [], available=False)
    _open_life(authed_page, base_url)

    expect(authed_page.locator("#lifeOsLiveGroup")).to_be_visible()
    expect(authed_page.locator("#lifeOsLiveUnknown")).to_have_text(
        "Couldn\u2019t check for running sessions.")


def test_the_group_is_absent_with_nothing_live(authed_page: Page, base_url: str) -> None:
    _mock_skills(authed_page)
    _mock_live(authed_page, [])
    with authed_page.expect_response(re.compile(r".*/api/life-os/live$")):
        _open_life(authed_page, base_url)
    expect(authed_page.locator("#lifeOsLiveGroup")).to_be_hidden()
    expect(authed_page.locator("#lifeOsSkillsHead")).to_be_hidden()

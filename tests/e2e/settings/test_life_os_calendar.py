"""Settings > Life OS > Google Calendar: the connection row, the writable
calendars and the two switches.

Hermetic: the Google routes are mocked, and the three config keys are served and
saved by the mock over the real ``GET /api/config``, so the walk starts from a
config that has none of them whatever this PC holds. One page walks the block:
both switches off when the keys were not read, a switch and a calendar pick each
saving only their own key, the connection sheet's reconnect command, and the
list that could not be read.
"""

from __future__ import annotations

import json
import re

import pytest
from playwright.sync_api import Page, expect

from tests.e2e._surface import surface
from tests.e2e.fixtures.ui import open_settings

pytestmark = [pytest.mark.smoke, pytest.mark.iphone]

_COMMAND = "py -m vendor.google_oauth --token state/google_token.json --scope calendar.readonly"
_PREFIX = "life_os_calendar_"


def _json(route, body: dict) -> None:
    route.fulfill(status=200, content_type="application/json", body=json.dumps(body))


def _mock(page: Page, calendars: dict) -> list:
    """Mock the block's three endpoints; returns the calendar keys each save sent."""
    saved: dict = {}
    posts: list = []

    def _config(route):
        if route.request.method == "POST":
            posts.append(route.request.post_data_json)
            saved.update(route.request.post_data_json)
            _json(route, {})
            return
        body = route.fetch().json()
        kept = {k: v for k, v in body.items() if not k.startswith(_PREFIX)}
        _json(route, {**kept, **saved})

    page.route(re.compile(r".*/api/config$"), _config)
    page.route(re.compile(r".*/api/google/connection$"), lambda route: _json(route, {"connections": [{
        "id": "calendar", "label": "Google Calendar", "state": "missing", "account": None,
        "scopes": [], "last_success": None, "consent_command": _COMMAND}]}))
    page.route(re.compile(r".*/api/skill-repo/calendar/calendars$"), lambda route: _json(route, calendars))
    return posts


def test_google_calendar_block(authed_page: Page, base_url: str) -> None:
    page = authed_page
    calendars = {"available": True, "reason": None, "calendars": [
        {"id": "primary", "name": "Primary calendar", "primary": True},
        {"id": "club-id", "name": "Swim club", "primary": False}]}
    posts = _mock(page, calendars)
    page.goto(base_url, wait_until="domcontentloaded")
    open_settings(page)

    create = page.locator("#lifeOsCalendarCreateToggle")
    delete = page.locator("#lifeOsCalendarDeleteToggle")
    value = page.locator('[data-settings-value="skill-repo-calendars"]')
    expect(value).to_have_text("None")
    expect(create).to_have_attribute("aria-checked", "false")
    expect(delete).to_have_attribute("aria-checked", "false")
    # Neither row label is cut off beside its switch.
    create.scroll_into_view_if_needed()
    assert page.locator("#paneSettings .settings-row-label").evaluate_all(
        "labels => labels.filter(l => /Skills|Writable|Google/.test(l.textContent))"
        ".filter(l => l.scrollWidth > l.clientWidth).map(l => l.textContent)") == []

    row = page.locator("#googleConnection .google-connection-row")
    expect(row).to_contain_text("Missing")
    row.click()
    sheet = page.locator(".google-connection-sheet")
    expect(sheet.locator(".google-connection-command")).to_have_text(_COMMAND)
    surface(page, "settings.google-detail")
    sheet.locator(".google-connection-done").click()
    expect(sheet).to_be_hidden()

    create.click()
    expect(create).to_have_attribute("aria-checked", "true")
    expect(delete).to_have_attribute("aria-checked", "false")

    page.locator('[data-sheet="calendarsSheet"]').click()
    switches = page.locator("#calendarsList [role=switch]")
    expect(switches).to_have_count(2)
    switches.first.click()
    expect(switches.first).to_have_attribute("aria-checked", "true")
    expect(switches.last).to_have_attribute("aria-checked", "false")
    page.locator("#calendarsSheet [data-sheet-close]").last.click()
    expect(value).to_have_text("1 calendar")
    assert posts == [{"life_os_calendar_allow_create": True},
                     {"life_os_calendar_write_ids": ["primary"]}]

    # A list that cannot be read says why, and the pick can still be turned off.
    calendars.update(available=False, reason="Google Calendar is not connected yet.", calendars=[])
    page.locator('[data-sheet="calendarsSheet"]').click()
    expect(page.locator("#calendarsStatus")).to_have_text("Google Calendar is not connected yet.")
    expect(page.locator("#calendarsRetry")).to_be_visible()
    expect(switches).to_have_count(1)
    expect(switches.first).to_have_attribute("aria-checked", "true")

"""Settings › Activity › Usage: who opened what, one origin group per tab.

Contract: the sheet opens on You; each tab shows only its own group's figures;
a tab with nothing says so; what has no known origin is named in the note; a ✕
and one Done; nothing spills sideways on a phone.

Hermetic: ``/api/usage/origins`` is answered by a route with synthetic figures.
"""

from __future__ import annotations

import json
import re

import pytest
from playwright.sync_api import Page, Route, expect

from tests.e2e.fixtures.ui import open_settings_sheet
from tests.e2e.fixtures.waits import stable_eval

pytestmark = pytest.mark.smoke

_ORIGINS_RE = re.compile(r".*/api/usage/origins\?.*")


def _scope(total: int, by_origin: dict, visits: int = 0) -> dict:
    return {
        "sessions": {"total": total, "per_day": total / 30, "phone_share": 0.75 if total else None,
                     "peak_hours": [9, 14, 21] if total else [], "by_origin": by_origin},
        "most_used": [{"id": "board-answers", "total": 90, "per_day": 3.0},
                      {"id": "chat", "total": 360, "per_day": 12.0},
                      {"id": "apps", "total": 15, "per_day": 0.5}],
        "activity": {"visits": visits, "views": visits * 4, "taps": visits * 2,
                     "events": visits * 6},
    }


_REPORT = {
    "days": 30, "covered_days": 30, "counting_since": "2026-10-01", "log_exists": True,
    "scopes": {
        "you": _scope(60, {"owner": 60}, visits=40),
        "lanes": _scope(45, {"chief": 3, "lane": 42}),
        "scripted": _scope(0, {}),
    },
    "unknown": {"events": 1200, "sessions_opened": 1},
}


@pytest.mark.iphone
def test_each_tab_shows_only_its_own_group(authed_page: Page, base_url: str) -> None:
    page = authed_page
    page.set_viewport_size({"width": 390, "height": 844})

    def handle(route: Route) -> None:
        route.fulfill(status=200, content_type="application/json", body=json.dumps(_REPORT))

    page.route(_ORIGINS_RE, handle)
    page.goto(base_url, wait_until="domcontentloaded")
    open_settings_sheet(page, "activityUsageSheet")
    sheet = page.locator("#activityUsageSheet")
    pressed = sheet.locator('#activityUsageScope [aria-pressed="true"]')
    values = sheet.locator("#activityUsageSessions .activity-usage-figure-value")
    more = sheet.locator("#activityUsageMore .activity-usage-figure-value")

    expect(pressed).to_have_text("You")
    expect(values).to_have_text(["60", "2", "75%", "09:00, 14:00, 21:00"])
    expect(more).to_have_text(["3 a day", "12 a day", "0.5 a day"])
    expect(page.locator("#activityUsageNote")).to_contain_text("1200 events and 1 session")
    expect(sheet.locator(".detail-header .detail-close")).to_have_count(1)
    expect(sheet.locator(".detail-actions .button-primary")).to_have_text("Done")

    sheet.locator('[data-scope="lanes"]').click()
    expect(values).to_have_text(["45", "1.5", "09:00, 14:00, 21:00"])
    expect(more).to_have_text(["3", "42"])

    spill = stable_eval(sheet.locator(".detail-card"), "c => c.scrollWidth - c.clientWidth")
    assert spill <= 1, spill

    sheet.locator('[data-scope="scripted"]').click()
    expect(page.locator("#activityUsageState")).to_contain_text("Nothing from Jobs or tests")
    expect(page.locator("#activityUsageReport")).to_be_hidden()

    # A reopen starts on your own figures again.
    sheet.locator(".detail-actions .button-primary").click()
    open_settings_sheet(page, "activityUsageSheet")
    expect(pressed).to_have_text("You")

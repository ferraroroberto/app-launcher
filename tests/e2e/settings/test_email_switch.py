"""Settings > This PC > Email through folder-explorer: off by default, and once on
the row reads folder-explorer's live state: Available, Folder Explorer not
answering, or Email not set up there.

Hermetic: ``/api/config`` is served and saved by the mock over the real route and
``/api/email/status`` answers what each step says, so no folder-explorer is asked.
"""

from __future__ import annotations

import json
import re

import pytest
from playwright.sync_api import Page, expect

from tests.e2e.fixtures.ui import open_settings

pytestmark = [pytest.mark.smoke]


def _json(route, body: dict) -> None:
    route.fulfill(status=200, content_type="application/json", body=json.dumps(body))


def test_the_row_is_off_then_reads_each_live_state(authed_page: Page, base_url: str) -> None:
    page = authed_page
    saved: dict = {}
    answer: dict = {}
    asked: list = []

    def _config(route):
        if route.request.method == "POST":
            saved.update(route.request.post_data_json)
            _json(route, {})
            return
        _json(route, {**route.fetch().json(), "email_enabled": False, **saved})

    def _status(route):
        asked.append(1)
        _json(route, {"enabled": True, "base_url": "", **answer})

    page.route(re.compile(r".*/api/config$"), _config)
    page.route(re.compile(r".*/api/email/status$"), _status)
    page.goto(base_url, wait_until="domcontentloaded")
    open_settings(page)

    toggle = page.locator("#emailEnabledToggle")
    hint = page.locator("#emailStatusHint")
    expect(toggle).to_have_attribute("aria-checked", "false")
    expect(hint).to_contain_text("Off")
    assert asked == []

    answer.update(state="unreachable", reason="Nothing answered. Is folder-explorer running?")
    toggle.click()
    expect(toggle).to_have_attribute("aria-checked", "true")
    expect(hint).to_have_text("Folder Explorer not answering")
    assert saved == {"email_enabled": True}

    answer.update(state="not-set-up", reason="no email folders are set")
    toggle.click()
    expect(toggle).to_have_attribute("aria-checked", "false")
    toggle.click()
    expect(hint).to_have_text("Email not set up there")
    expect(hint).to_have_attribute("title", "no email folders are set")

    answer.update(state="available", reason="")
    toggle.click()
    toggle.click()
    expect(hint).to_have_text("Available")

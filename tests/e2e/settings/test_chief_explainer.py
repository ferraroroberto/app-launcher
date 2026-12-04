"""Settings > Chief > How the chief works: the loop, the live values and their settings (#2843)."""

from __future__ import annotations

import json

import pytest
from playwright.sync_api import Page, expect

from tests.e2e.fixtures.ui import open_settings_sheet

pytestmark = pytest.mark.smoke


def _mock_explainer_and_save(page: Page) -> None:
    """A payload whose stall value is whatever the last config save stored."""
    stored = {"chief_stall_minutes": 45}

    def _explainer(route):
        minutes = stored["chief_stall_minutes"]
        route.fulfill(content_type="application/json", body=json.dumps({
            "steps": [{"id": "doorbell", "label": "Doorbell", "text": "It rings."}],
            "now": [{"key": "chief_stall_minutes", "value": minutes,
                     "text": f"Stall watchdog {minutes} min", "setting": "chiefStallMinutes"}],
            "asks": ["A decision is yours to make."],
            "never": ["Approves a permission prompt."],
            "rules": ["One session per Telegram bot."],
        }))

    def _config(route):
        if route.request.method != "POST":
            route.continue_()
            return
        stored.update(route.request.post_data_json)
        route.fulfill(content_type="application/json", body=json.dumps({"ok": True}))

    page.route("**/api/config/chief-explainer", _explainer)
    page.route("**/api/config", _config)


@pytest.mark.iphone
def test_chief_explainer_expands_links_and_follows_a_save(
    authed_page: Page, base_url: str
) -> None:
    _mock_explainer_and_save(authed_page)
    authed_page.goto(f"{base_url}/", wait_until="domcontentloaded")
    open_settings_sheet(authed_page, "chiefSheet")

    step = authed_page.locator("#chiefLoop button")
    detail = authed_page.locator("#chiefLoopDetail")
    expect(detail).to_be_hidden()
    step.click()
    expect(detail).to_have_text("It rings.")
    expect(step).to_have_attribute("aria-expanded", "true")
    step.click()
    expect(detail).to_be_hidden()

    value = authed_page.locator("#chiefNow button")
    expect(value).to_have_text("Stall watchdog 45 min")
    expect(value).to_have_css("min-height", "44px")
    value.click()
    field = authed_page.locator("#chiefStallMinutes")
    expect(field).to_be_focused()
    expect(field).to_be_in_viewport()

    field.fill("60")
    field.blur()
    expect(value).to_have_text("Stall watchdog 60 min")

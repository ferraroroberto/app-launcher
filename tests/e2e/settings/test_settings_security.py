"""Settings > Security: the Password row and the vendored Set password sheet.

The route itself (set, then sign in) is pinned by
``tests/api/webapp/test_webapp_api_security_password.py``; here it is mocked,
and what is pinned is this app's wiring: the group's rows, the authorized
POST, and Restart now reaching the app's own restart sheet.
"""

from __future__ import annotations

import json
import re

import pytest
from playwright.sync_api import Page, expect

from tests.e2e.fixtures.ui import open_settings

pytestmark = pytest.mark.smoke


@pytest.mark.parametrize("restart_needed", [False, True])
def test_set_password_from_settings(authed_page: Page, base_url: str, restart_needed: bool) -> None:
    posted = []

    def route_password(route):
        if route.request.method == "POST":
            posted.append(route.request.post_data_json)
            body = {"restart_needed": restart_needed}
        else:
            body = {"configured": False}
        route.fulfill(status=200, content_type="application/json", body=json.dumps(body))

    authed_page.route(re.compile(r".*/api/security/password$"), route_password)
    authed_page.goto(base_url)
    open_settings(authed_page)

    group = authed_page.locator('[data-surface="shared.security"]')
    expect(group.locator(".settings-row-label")).to_have_text(["Password", "Passkeys", "API tokens"])
    row = group.locator("#securityPasswordRow")
    value = row.locator("[data-security-password-state]")
    expect(value).to_have_text("Not set")

    row.click()
    sheet = authed_page.locator('[data-surface="shared.set-password"]')
    sheet.locator(".security-password-new").fill("4821 test")
    sheet.locator(".security-password-confirm").fill("4821 test")
    sheet.locator(".security-password-save").click()

    expect(sheet.locator(".security-password-title")).to_have_text("Password saved")
    expect(value).to_have_text("Set")
    assert posted == [{"password": "4821 test"}]

    restart = sheet.locator(".security-password-restart")
    if not restart_needed:
        expect(restart).to_be_hidden()
        sheet.locator(".security-password-done").click()
        expect(sheet).to_be_hidden()
        return
    restart.click()
    expect(authed_page.locator('[data-surface="app.restart-sheet"]')).to_be_visible()

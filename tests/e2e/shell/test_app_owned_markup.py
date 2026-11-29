"""Regression pin for #2457: app-owned markup the design review reads.

A project folder name or a registry app name is the user's own words
(``data-user-content``, TYPE-06); a project row's branch line never wraps
(COMP-07); a loopback hub address and a snake_case token in a session title are
not drawn as ordinary text (COMP-11); every listing is a ``pre`` at 13px
(COMP-17). Content is synthetic.
"""

from __future__ import annotations

import re

import pytest
from playwright.sync_api import Page, Route, expect

from tests.e2e.code.test_code_row_status_age import _session
from tests.e2e.shell.test_row_name_typography import _json_route, _mock

pytestmark = [pytest.mark.smoke, pytest.mark.iphone]


def _loopback_hub(route: Route) -> None:
    if route.request.method != "GET":
        route.continue_()
        return
    response = route.fetch()
    route.fulfill(response=response,
                  json={**response.json(), "llm_hub_url": "http://127.0.0.1:8000"})


def test_app_owned_markup_follows_the_design_contracts(
    authed_page: Page, base_url: str
) -> None:
    _mock(authed_page)
    _json_route(authed_page, re.compile(r".*/api/claude-code/sessions$"), {"sessions": [
        _session("s-snake", "demo", "working", 60, manual_title="fix demo_module paths"),
    ]})
    authed_page.route("**/api/config", _loopback_hub)
    authed_page.goto(f"{base_url}/", wait_until="domcontentloaded")

    project = authed_page.locator('.coding-item[data-id="longproj"]')
    expect(project.locator(".action-row-title")).to_have_attribute("data-user-content", "")
    expect(project.locator(".action-row-meta-text")).to_have_text(re.compile(r"^on feat/"))
    expect(authed_page.locator('#appsList .app-row[data-id="longapp"] .action-row-title')
           ).to_have_attribute("data-user-content", "")
    expect(authed_page.locator('#sessionsList li[data-session-id="s-snake"] .srow-title code')
           ).to_have_text("demo_module")
    expect(authed_page.locator('[data-settings-value="hub"]')).to_have_text("This PC")

    listings = authed_page.evaluate("""() => {
      const made = ['jobs-output-tail', 'jobs-webhook-payload-body'].map(name => {
        const el = document.body.appendChild(document.createElement('pre'));
        el.className = name;
        return el;
      });
      const all = [...document.querySelectorAll('.flags-preview'), ...made];
      const out = all.map(el => [el.tagName, getComputedStyle(el).fontSize]);
      made.forEach(el => el.remove());
      return out;
    }""")
    assert listings == [["PRE", "13px"]] * 8, listings

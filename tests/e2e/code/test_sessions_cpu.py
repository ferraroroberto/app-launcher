"""The Sessions card's CPU fold: folded by default, the total on show, unknown never 0%."""

from __future__ import annotations

import json
import re

import pytest
from playwright.sync_api import Page, expect

from tests.e2e._surface import surface

pytestmark = [pytest.mark.smoke, pytest.mark.iphone]

_CPU = {"state": "ok", "percent": 56, "owners": [
    {"id": "lane", "percent": 22.0}, {"id": "job", "percent": 0.4}, {"id": "app", "percent": 21.0},
    {"id": "other", "percent": 12.6}, {"id": "idle", "percent": 44.0}]}


def test_the_cpu_fold_shows_the_total_then_the_owners_in_both_themes(
    authed_page: Page, base_url: str
) -> None:
    body = {"sessions": [], "cpu": _CPU}
    authed_page.route(re.compile(r".*/api/claude-code/sessions$"), lambda route: route.fulfill(
        status=200, content_type="application/json", body=json.dumps(body)))
    authed_page.set_viewport_size({"width": 390, "height": 844})
    authed_page.goto(f"{base_url}/", wait_until="domcontentloaded")
    fold = authed_page.locator(".sessions-card #cpuFold")
    rows = fold.locator("li.cpu-owner")
    expect(fold.locator("#cpuFoldLine")).to_have_text("56% of this PC")
    expect(rows.first).to_be_hidden()
    # After the session rows, before Waiting to start.
    assert fold.evaluate("el => el.previousElementSibling.id === 'sessionsEmpty'"
                         " && el.nextElementSibling.id === 'nextStart'")

    fold.locator("summary").click()
    expect(rows).to_have_text(["Lanes22%", "Jobs<1%", "Apps21%", "Other13%", "Idle44%"])
    bar = fold.locator("#cpuBar")
    for theme in ("first", "toggled"):
        expect(bar).to_be_visible()
        widths = bar.evaluate("el => Array.from(el.children, c => c.getBoundingClientRect().width"
                              " / el.getBoundingClientRect().width * 100)")
        assert widths == pytest.approx([22.0, 0.4, 21.0, 12.6], abs=0.5), (theme, widths)
        # Every part is painted and none is the bare (idle) track.
        fills = bar.evaluate("el => [el, ...el.children].map(c => getComputedStyle(c).backgroundColor)")
        assert len(set(fills)) == len(fills), (theme, fills)
        assert authed_page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
        if theme == "first":
            authed_page.locator("#themeToggle").click()
    surface(authed_page, "code.sessions-cpu")

    body["cpu"] = {"state": "unknown", "percent": None, "owners": None}
    authed_page.reload(wait_until="domcontentloaded")
    expect(fold.locator("#cpuFoldLine")).to_have_text("unknown")
    expect(rows).to_have_count(0)
    expect(bar).to_be_hidden()

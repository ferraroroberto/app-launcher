"""The Sessions card's Waiting to start fold (#3588): folded by default, its summary always on show."""

from __future__ import annotations

import json
import re

import pytest
from playwright.sync_api import Page, expect

from tests.e2e._surface import surface

pytestmark = [pytest.mark.smoke, pytest.mark.iphone]

_HELD = "3 of 9 lanes · 6 free · held: CPU 100%, starts at 85% or below"
_CPU = "CPU busy, starts at 85% or below"


def test_waiting_to_start_folds_and_says_why(authed_page: Page, base_url: str) -> None:
    answer = {"state": "ok", "summary": _HELD, "empty": "No queued work can start now.", "rows": [
        {"title": "Show the next lanes", "repo": "alpha", "number": 7, "reason": _CPU},
        {"title": "A long title that has to end in an ellipsis on a phone rather than wrap to more lines",
         "repo": "a-rather-long-repo-name", "number": 1234, "reason": _CPU},
    ]}
    authed_page.route(re.compile(r".*/api/board/next-to-start$"), lambda route: route.fulfill(
        status=200, content_type="application/json", body=json.dumps(answer)))
    authed_page.goto(f"{base_url}/", wait_until="domcontentloaded")
    fold = authed_page.locator(".sessions-card #nextStart")
    rows = fold.locator("li.next-start-row")
    expect(fold.locator("#nextStartSummary")).to_have_text(_HELD)
    expect(rows).to_have_count(2)
    expect(rows.first).to_be_hidden()

    fold.locator("summary").click()
    expect(rows.nth(0)).to_be_visible()
    expect(rows.nth(0).locator(".action-row-title")).to_have_text("Show the next lanes")
    expect(rows.nth(0).locator(".action-row-meta")).to_have_text(f"alpha#7 · {_CPU}")
    # One line however long the repo's name, and the reason is never the part that is cut.
    lines = rows.evaluate_all("els => els.map(el => el.querySelector('.action-row-meta').getBoundingClientRect().height)")
    assert lines[0] == lines[1]
    assert rows.nth(1).locator(".next-start-reason").evaluate("el => el.scrollWidth <= el.clientWidth + 1"
        " && el.getBoundingClientRect().right <= el.closest('li').getBoundingClientRect().right")
    expect(fold.locator("#nextStartEmpty")).to_be_hidden()
    expect(fold.locator("button, .chip")).to_have_count(0)
    assert authed_page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    surface(authed_page, "code.waiting-to-start")

    # A failed reading never keeps an old hold on screen, nor reads as an empty queue.
    answer.update(state="unknown", summary="not known right now", empty="Could not read what starts next.", rows=[])
    authed_page.reload(wait_until="domcontentloaded")
    expect(fold.locator("#nextStartSummary")).to_have_text("not known right now")
    expect(rows).to_have_count(0)

    answer.update(state="off", summary="", empty="")
    authed_page.reload(wait_until="domcontentloaded")
    expect(fold).to_be_hidden()

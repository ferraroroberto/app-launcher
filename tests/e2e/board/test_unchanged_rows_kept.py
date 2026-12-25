"""A poll redraws only the rows that changed, on Jobs and on the Board (#3310).

Every poll replaced every row, which cost a phone hundreds of ms of blocked
main thread on each revisit. Each row drawn first is marked in the page; after
the next answer the mark is still there only if the node is the same one. The
Board rows carry a kebab, whose menu id is new on every build, and a session
card whose ``age_seconds`` moves while its drawn age does not. All names are
fictional.
"""

from __future__ import annotations

import json
import re

import pytest
from playwright.sync_api import Page, expect

from tests.e2e.board._support import _board_payload

pytestmark = pytest.mark.smoke


def _job(job_id: str, running: bool = False) -> dict:
    return {
        "id": job_id, "name": "Fictional " + job_id, "target_kind": "py",
        "schedule_chip": "", "running": running, "stuck": False, "paused": False,
        "params": [], "schedule": {"type": "none"}, "last_run": None,
        "stats": {"last7": []},
    }


def _issue(number: int, title: str) -> dict:
    return {
        "kind": "issue", "repo": "app-launcher", "number": number, "title": title,
        "url": "https://example.invalid/%d" % number,
        "updated_at": "2026-01-01T09:00:00Z", "labels": [],
    }


def _serve(page: Page, pattern: str, body_of) -> None:
    page.route(re.compile(pattern), lambda route: route.fulfill(
        status=200, content_type="application/json", body=json.dumps(body_of())))


def _mark(page: Page, rows: str) -> None:
    page.locator(rows).evaluate_all("els => els.forEach(el => { el.__drawn = true; })")


def _kept(page: Page, row: str) -> bool:
    return page.locator(row).evaluate("el => !!el.__drawn")


def test_a_poll_keeps_the_rows_that_did_not_change(
    authed_page: Page, base_url: str
) -> None:
    page = authed_page
    changed = {"yes": False}

    def jobs() -> dict:
        return {"jobs": [_job("steady"), _job("moving", running=changed["yes"])]}

    def board() -> dict:
        payload = _board_payload()
        payload["columns"]["backlog"] = [
            _issue(1, "Steady issue"),
            _issue(2, "Renamed issue" if changed["yes"] else "Moving issue"),
        ]
        payload["columns"]["claude_turn"][0]["age_seconds"] = 245 if changed["yes"] else 240
        return payload

    _serve(page, r".*/api/jobs(\?.*)?$", jobs)
    _serve(page, r".*/api/board(\?.*)?$", board)
    page.goto(f"{base_url}/", wait_until="domcontentloaded")

    page.locator("#tabJobs").click()
    steady_job = "#jobsList li.job-row[data-id='steady']"
    moving_job = "#jobsList li.job-row[data-id='moving']"
    expect(page.locator(moving_job)).to_be_attached()
    _mark(page, "#jobsList li.job-row")
    changed["yes"] = True
    page.locator("#tabJobs").click()  # the tab reads again, as the poll does
    expect(page.locator(moving_job)).to_contain_text("running now")
    assert _kept(page, steady_job), "an unchanged job row was rebuilt"
    assert not _kept(page, moving_job), "a changed job row was left as it was"

    changed["yes"] = False
    page.locator("#tabBoard").click()
    backlog = "#paneBoard .board-list[data-col='backlog'] li.board-item-issue"
    steady_issue = backlog + ":has-text('Steady issue')"
    session = "#paneBoard li.board-item-session[data-session-id='s-work']"
    expect(page.locator(backlog + ":has-text('Moving issue')")).to_be_attached()
    expect(page.locator(session)).to_be_attached()
    _mark(page, "#paneBoard li.board-item")
    changed["yes"] = True
    page.locator("#tabBoard").click()
    renamed = backlog + ":has-text('Renamed issue')"
    expect(page.locator(renamed)).to_be_attached()
    assert _kept(page, steady_issue), "an unchanged Backlog row was rebuilt"
    assert _kept(page, session), "a session card was rebuilt for an unseen age change"
    assert not _kept(page, renamed), "a changed Backlog row was left as it was"

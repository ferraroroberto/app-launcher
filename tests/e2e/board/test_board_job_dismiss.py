"""Board: dismiss a failed job alert or a red CI card once it has been dealt with.

A failed or unconfirmed run's card, and a red CI workflow's, carries a dismiss
verb; tapping it POSTs the run's dismissal and drops the card, the lane count
and the header's "failing" count. A stuck or unreadable job card and an
unreadable CI repo's card describe a live problem and have no such verb, and
so does a supervised part: a flagged one counts as failing and carries its
restart command to copy instead, or, for a coding session that died without a
clean end, a Restart that asks first and then resumes the conversation.
Hermetic: the board and the dismiss routes are mocked, and the server-side
half is covered by tests/unit/jobs/test_jobs_dismissed.py and
tests/unit/board/test_ci_dismissed.py.
"""

from __future__ import annotations

import json as _json
import re

import pytest
from playwright.sync_api import Page, expect

from tests.e2e.board._support import (
    _board_payload,
    _mock_board,
    _open_board,
    _route_board_from,
)
from tests.e2e.fixtures.waits import flush_requests, wait_until

pytestmark = pytest.mark.smoke


def _job(job_id: str, state: str, run_id: str | None) -> dict:
    return {
        "kind": "job", "job_id": job_id, "job_name": job_id.replace("-", " "),
        "state": state, "run_id": run_id,
        "finished_at": "2026-07-02T09:02:00" if state != "stuck" else None,
        "age_seconds": 600,
    }


RECOVER = r".venv\Scripts\python.exe -m src.launching.ps_script scripts\restart-session-host.ps1 -Confirm"


def _part(
    part: str, title: str, part_state: str, reason: str, recover: str = "",
    restart: dict | None = None,
) -> dict:
    card = {
        "kind": "part", "part": part, "title": title, "part_state": part_state,
        "state": "failed" if part_state == "flagged" else "unknown",
        "reason": reason, "recover": recover,
    }
    if restart:
        card["restart"] = restart
    return card


def _mock_session_restart(page: Page) -> list[str]:
    """Answer the dead session's restart route; the urls it was posted to."""
    posted: list[str] = []
    page.route(re.compile(r".*/api/board/sessions/s7/restart$"), lambda route: (
        posted.append(route.request.url),
        route.fulfill(status=200, content_type="application/json",
                      body=_json.dumps({"restarted": True, "stopped": True})))[1])
    return posted


def _confirm_restart(page: Page, button, posted: list[str]) -> None:
    """Tap Restart: it asks first and posts only once the owner confirms."""
    button.click()
    confirm = page.locator("#confirmDialog")
    expect(confirm.locator("#confirmDialogTitle")).to_contain_text("Restart repo-b")
    assert posted == []
    with page.expect_response(re.compile(r".*/api/board(?:\?.*)?$")):
        confirm.locator("#confirmDialogOk").click()
    assert len(posted) == 1


def _ci(repo: str, workflow: str, run_id: int) -> dict:
    return {
        "kind": "ci", "repo": repo, "state": "failed", "workflow": workflow,
        "run_id": run_id, "run_url": f"https://github.com/example/{repo}/actions/runs/{run_id}",
        "conclusion": "failure", "age_seconds": 3600, "error": None,
    }


def test_dismissing_a_failed_job_or_ci_card_drops_it_and_the_failing_count(
    authed_page: Page, base_url: str
) -> None:
    payload = _board_payload()
    payload["columns"]["other"] = [
        _job("weekly-photos", "failed", "20260702T090200"),
        _job("digest", "unconfirmed", "20260702T091000"),
        _job("wedged", "stuck", "20260702T080000"),
        {"kind": "job", "job_id": "locked", "job_name": "locked",
         "state": "unreadable", "run_id": None, "finished_at": None,
         "age_seconds": None, "error": "[WinError 5] Access is denied"},
        _ci("alpha", "ci", 10),
        {"kind": "ci", "repo": "gamma", "state": "unknown", "workflow": None,
         "run_url": None, "age_seconds": None, "error": "HTTP 404"},
        _part("session-host", "Session host", "flagged", "not reachable", RECOVER),
        _part("channel-plugin:demo", "Channel bot demo: plugin server", "down",
              "restarted once automatically; waiting for its plugin server"),
        _part("session:s7", "Session repo-b", "flagged",
              "the session ended and its end-of-session hook never fired",
              restart={"session_id": "s7", "name": "repo-b"}),
    ]
    _mock_board(authed_page)
    current = {"body": payload}
    _route_board_from(authed_page, current)

    dismissals: list[str] = []

    def _dismiss(route) -> None:
        # What the server does: the dismissed run raises no card any more.
        sent = _json.loads(route.request.post_data or "{}")
        run_id = sent.get("run_id") or route.request.url.split("/runs/")[1].split("/")[0]
        dismissals.append(f"{route.request.method} {route.request.url.split('/api/')[1]} {sent}")
        other = current["body"]["columns"]["other"]
        current["body"]["columns"]["other"] = [c for c in other if c.get("run_id") != run_id]
        route.fulfill(
            status=200, content_type="application/json", body=_json.dumps({"dismissed": True}),
        )

    authed_page.route(re.compile(r".*/api/jobs/[^/]+/runs/[^/]+/dismiss$"), _dismiss)
    authed_page.route(re.compile(r".*/api/board/ci/dismiss$"), _dismiss)
    restarts = _mock_session_restart(authed_page)
    _open_board(authed_page, base_url)

    lane = authed_page.locator('.board-list[data-col="other"]')
    failed = lane.locator("li.board-item-job.is-failed")
    unconfirmed = lane.locator("li.board-item.is-unconfirmed")
    expect(failed).to_have_count(1)
    expect(failed.locator(".board-job-dismiss")).to_have_count(1)
    expect(unconfirmed.locator(".board-job-dismiss")).to_have_count(1)
    # Stuck and unreadable describe a live problem: no verb.
    expect(lane.locator("li.board-item.is-stuck .board-job-dismiss")).to_have_count(0)
    expect(lane.locator("li.board-item.is-unreadable .board-job-dismiss")).to_have_count(0)
    ci_failed = lane.locator("li.board-item-ci.is-failed")
    expect(ci_failed.locator(".board-ci-dismiss")).to_have_count(1)
    # An unreadable CI repo describes a live problem too: no verb.
    expect(lane.locator("li.board-item-ci.is-unknown .board-ci-dismiss")).to_have_count(0)
    # A flagged supervised part is a failure with its restart command to copy
    # and no dismiss; one still in its one automatic restart is not counted.
    flagged = lane.locator("li.board-item-part.is-flagged").first
    expect(flagged).to_contain_text("needs you")
    expect(flagged.locator(".board-part-copy")).to_have_count(1)
    expect(lane.locator("li.board-item-part.is-down .board-part-copy")).to_have_count(0)
    # A flagged dead session has a Restart, not the copy button; only the
    # owner's confirmed tap posts it.
    restart = lane.locator("li.board-item-part .board-part-restart")
    expect(restart).to_have_count(1)
    expect(restart).to_have_attribute("aria-label", "Restart repo-b")
    expect(authed_page.locator("#boardColOther .board-count")).to_have_text("9")
    expect(authed_page.locator("#boardHeadStatus")).to_contain_text("5 failing")

    failed.locator(".board-job-dismiss").click()

    wait_until(authed_page, lambda: len(dismissals) == 1, "the dismiss POST")
    flush_requests(authed_page)
    assert dismissals == ["POST jobs/weekly-photos/runs/20260702T090200/dismiss {}"]
    expect(failed).to_have_count(0)
    expect(unconfirmed).to_have_count(1)
    expect(authed_page.locator("#boardColOther .board-count")).to_have_text("8")
    expect(authed_page.locator("#boardHeadStatus")).to_contain_text("4 failing")

    ci_failed.locator(".board-ci-dismiss").click()

    wait_until(authed_page, lambda: len(dismissals) == 2, "the CI dismiss POST")
    flush_requests(authed_page)
    assert dismissals[1] == "POST board/ci/dismiss {'repo': 'alpha', 'workflow': 'ci', 'run_id': 10}"
    expect(ci_failed).to_have_count(0)
    expect(lane.locator("li.board-item-ci.is-unknown")).to_have_count(1)
    expect(authed_page.locator("#boardColOther .board-count")).to_have_text("7")
    expect(authed_page.locator("#boardHeadStatus")).to_contain_text("3 failing")

    _confirm_restart(authed_page, restart, restarts)

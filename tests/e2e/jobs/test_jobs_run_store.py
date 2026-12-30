"""Jobs run-store UI regression coverage for issue #71.

Since #1438 the run store (retention counts, artifacts and the run list)
lives in the job sheet (``dialog#jobSheet`` / ``#jobSheetBody``)
opened from a job row, and a run-output search hit opens that sheet ON the
hit's run instead of expanding an inline accordion.
"""

from __future__ import annotations

import json
import re

import pytest
from playwright.sync_api import Page, expect

pytestmark = pytest.mark.smoke

def _demo_job_fixtures() -> tuple[dict, dict, dict]:
    """Build the demo job, its one run and that run's detail payload."""
    fake_job = {
        "id": "demo",
        "name": "Demo artifact job",
        "target_kind": "python",
        "schedule": {"type": "none"},
        "schedule_chip": "",
        "next_run": None,
        "next_run_epoch": None,
        "running": False,
        "stuck": False,
        "queue_depth": 0,
        "run_count": 21,
        "last_run": {
            "run_id": "r1",
            "status": "success",
            "started_at": "2026-07-16T09:00:00",
            "duration_seconds": 2.5,
        },
        "stats": {
            "p50": 2.5,
            "p95": 3.0,
            "success_rate_30d": 1.0,
            "completed_count": 21,
            "last7": [{"run_id": "r1", "status": "success"}],
        },
        "params": [],
    }
    fake_run = {
        "run_id": "r1",
        "status": "success",
        "started_at": "2026-07-16T09:00:00",
        "trigger": "manual",
        "exit_code": 0,
        # Long enough that the meta line cannot fit a phone's width.
        "params": {"recipient": "a-rather-long-value-that-overflows-the-row"},
    }
    detail = {
        "run": {
            **fake_run,
            "duration_seconds": 2.5,
            "output_tail": "unique-needle\nreport complete\n",
            "artifacts": [
                {"name": "report.csv", "size": 42, "mtime": "2026-07-16T09:00:03"}
            ],
            "webhook_payload": None,
        }
    }
    return fake_job, fake_run, detail


def _mock_jobs_routes(authed_page: Page, fake_job: dict, fake_run: dict, detail: dict) -> None:
    """Route the jobs list, search, runs and run detail."""

    authed_page.route(
        re.compile(r".*/api/jobs(\?.*)?$"),
        lambda route: route.fulfill(
            status=200,
            content_type="application/json",
            body=json.dumps({"jobs": [fake_job]}),
        ),
    )
    authed_page.route(
        re.compile(r".*/api/jobs/runs/search.*"),
        lambda route: route.fulfill(
            status=200,
            content_type="application/json",
            body=json.dumps(
                {
                    "matches": [
                        {
                            "job_id": "demo",
                            "run_id": "r1",
                            "status": "success",
                            "started_at": "2026-07-16T09:00:00",
                            "snippet": "unique-needle report complete",
                        }
                    ]
                }
            ),
        ),
    )
    authed_page.route(
        re.compile(r".*/api/jobs/demo/runs$"),
        lambda route: route.fulfill(
            status=200,
            content_type="application/json",
            body=json.dumps({"runs": [fake_run]}),
        ),
    )

    authed_page.route(
        re.compile(r".*/api/jobs/demo/runs/r1$"),
        lambda route: route.fulfill(
            status=200, content_type="application/json", body=json.dumps(detail)
        ),
    )


@pytest.mark.iphone
def test_search_jump_artifact_link_and_one_line_run_row(
    authed_page: Page, base_url: str
) -> None:
    _mock_jobs_routes(authed_page, *_demo_job_fixtures())

    authed_page.goto(f"{base_url}/", wait_until="domcontentloaded")
    authed_page.locator("#tabJobs").click()
    row = authed_page.locator("#jobsList li.job-row[data-id='demo']")
    expect(row).to_be_visible()
    # Retention counts live in the detail block of the job sheet (#1130, #1438).
    row.locator("button.action-row-main").click()
    sheet = authed_page.locator("#jobSheet")
    expect(sheet).to_be_visible()
    details = sheet.locator("[data-role='job-details']")
    expect(details).to_contain_text("21 kept")

    expect(sheet.locator(".jobs-artifacts")).to_be_visible()
    artifact = sheet.locator(".jobs-artifacts a")
    expect(artifact).to_have_text(re.compile(r"report\.csv"))
    assert "/artifacts/report.csv" in (artifact.get_attribute("href") or "")

    # Close the sheet (it is modal on a phone) and search from the list.
    authed_page.locator("#jobSheetClose").click()
    expect(sheet).not_to_be_visible()
    authed_page.locator("#jobsSearchInput").fill("unique-needle")
    hit = authed_page.locator("#jobsList .job-search-hit")
    expect(hit).to_be_visible()
    expect(hit).to_contain_text("unique-needle")
    hit.locator("button.action-row-main").click()
    # The hit opens the sheet on that run: its output shows and it is selected.
    expect(sheet).to_be_visible()
    expect(sheet.locator(".jobs-output-tail")).to_contain_text("report complete")
    expect(sheet.locator(".jobs-run-btn.selected")).to_have_count(1)

    # A run is one line: the meta text is clipped with an ellipsis, never wrapped.
    meta = sheet.locator(".jobs-run-meta")
    expect(meta).to_have_css("white-space", "nowrap")
    expect(meta).to_have_css("text-overflow", "ellipsis")
    expect(meta).to_have_attribute("title", re.compile("overflows-the-row"))
    expect(sheet.locator(".jobs-runs-list button")).to_have_count(1)

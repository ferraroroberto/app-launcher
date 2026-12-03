"""Board Done lane: Issue / PR / Proof actions, the "no proof" gap and the proof judge's verdict."""

from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone

import pytest
from playwright.sync_api import Page, expect

from tests.e2e.board._support import (
    _board_payload,
    _iso_utc,
    _mock_board,
    _open_board,
    _unfold,
)
from tests.e2e.fixtures.waits import stable_eval

pytestmark = pytest.mark.smoke

REPORT = (
    "<!doctype html><html><body><h1>Walkthrough demo-project PR 21</h1>"
    "<p>Layout lint: clean on every captured leg.</p></body></html>"
)


def _closed(number: int, title: str, closed: datetime, **extra) -> dict:
    return {
        "kind": "issue", "repo": "demo-project", "number": number, "title": title,
        "url": f"u{number}", "updated_at": _iso_utc(closed), "closed_at": _iso_utc(closed),
        "state": "closed", "labels": [], **extra,
    }


@pytest.mark.iphone
def test_done_rows_show_proof_no_proof_or_nothing(
    authed_page: Page, base_url: str
) -> None:
    now = datetime.now(timezone.utc)
    payload = _board_payload()
    payload["columns"]["done"] = [
        _closed(11, "ui change with a report", now - timedelta(minutes=5), proof="available", proof_pr=21,
                pr=21, pr_url="https://example.invalid/pull/21"),
        _closed(12, "ui change without one", now - timedelta(minutes=10), proof="missing", proof_pr=22,
                pr=22, pr_url="https://example.invalid/pull/22"),
        _closed(13, "docs change", now - timedelta(minutes=15)),
    ]
    _mock_board(authed_page, payload)
    fetched: list = []

    def serve_report(route) -> None:
        fetched.append(route.request.url)
        route.fulfill(status=200, content_type="text/html", body=REPORT)

    authed_page.route(re.compile(r".*/api/board/proof/demo-project/21$"), serve_report)
    authed_page.set_viewport_size({"width": 390, "height": 844})
    _open_board(authed_page, base_url)
    _unfold(authed_page, "boardColDone")

    rows = authed_page.locator("#boardColDone li.board-item")
    expect(rows).to_have_count(3)
    with_report, without, plain = rows.nth(0), rows.nth(1), rows.nth(2)
    expect(with_report.locator(".board-proof-chip")).to_have_text("Proof")
    expect(without.locator(".board-proof-none")).to_have_text("no proof")
    expect(without.locator(".board-proof-chip")).to_have_count(0)
    expect(plain.locator(".board-proof-chip, .board-proof-none, .board-done-pr")).to_have_count(0)
    # PR once a merged PR is known, Proof only with a stored report; the issue is the row's tap.
    expect(with_report.locator(".board-done-action .chip")).to_have_text(["Pull request", "Proof"])
    expect(without.locator(".board-done-action .chip")).to_have_text(["Pull request"])
    expect(plain.locator(".board-done-action")).to_have_count(0)
    # Reading the board fetched no report: it is read on tap only.
    assert fetched == []

    button = with_report.locator(".board-done-action", has=authed_page.locator(".board-proof-chip"))
    # The Board re-renders its rows on every poll: read the box off the live node.
    box = stable_eval(button, "el => { const r = el.getBoundingClientRect();"
                              " return { w: r.width, h: r.height }; }")
    assert box["h"] >= 44 and box["w"] >= 44

    button.click()
    viewer = authed_page.locator("#htmlViewer")
    expect(viewer).to_be_visible()
    expect(authed_page.locator("#htmlViewerName")).to_have_text("demo-project-21.html")
    expect(authed_page.frame_locator("#htmlViewerBody iframe").locator("h1")).to_have_text(
        "Walkthrough demo-project PR 21")
    assert len(fetched) == 1
    assert authed_page.evaluate("() => document.getElementById('htmlViewerBody').firstElementChild"
                                ".getAttribute('sandbox')") == ""
    authed_page.locator("#htmlViewerClose").click()
    expect(viewer).not_to_be_visible()


def _verdict(state: str, **extra) -> dict:
    return {"state": state, "shots": 8, "matrix": "phone and desktop, light and dark",
            "gate": "PASS", "additions": 188, "deletions": 4, "issue": 1, **extra}


@pytest.mark.iphone
def test_done_rows_show_the_proof_judges_verdict(authed_page: Page, base_url: str) -> None:
    now = datetime.now(timezone.utc)
    payload = _board_payload()
    judged = {"proof": "available", "pr_url": "https://example.invalid/pull/1"}
    payload["columns"]["done"] = [
        _closed(31, "judged clean", now - timedelta(minutes=1), proof_pr=41, pr=41, **judged,
                verdict=_verdict("ok", summary="Matches all 4 criteria.")),
        _closed(32, "judged with a doubt", now - timedelta(minutes=2), proof_pr=42, pr=42, **judged,
                verdict=_verdict("doubt", doubts=["Faint fragment beside the button on the phone shot"])),
        _closed(33, "not judged", now - timedelta(minutes=3), proof_pr=43, pr=43, **judged,
                verdict=_verdict("not_judged", reason="the model hub did not answer")),
        _closed(34, "no proof", now - timedelta(minutes=4), proof="missing", proof_pr=44, pr=44,
                pr_url="https://example.invalid/pull/44"),
    ]
    _mock_board(authed_page, payload)
    filed: list = []
    accepted: list = []

    def file_issue(route) -> None:
        filed.append(route.request.post_data_json)
        route.fulfill(status=200, content_type="application/json",
                      body='{"repo": "demo-project", "url": "https://example.invalid/issues/9"}')

    def accept(route) -> None:
        accepted.append(route.request.method)
        body = _verdict("doubt", doubts=["Faint fragment beside the button on the phone shot"],
                        accepted_at="2026-12-03T10:00:00Z")
        route.fulfill(status=200, content_type="application/json",
                      body=json.dumps({"verdict": body}))

    authed_page.route(re.compile(r".*/api/board/issues/file$"), file_issue)
    authed_page.route(re.compile(r".*/api/board/proof/demo-project/42/accept$"), accept)
    authed_page.set_viewport_size({"width": 390, "height": 844})
    _open_board(authed_page, base_url)
    _unfold(authed_page, "boardColDone")

    rows = authed_page.locator("#boardColDone li.board-item")
    expect(rows).to_have_count(4)
    ok, doubt, unjudged, missing = rows.nth(0), rows.nth(1), rows.nth(2), rows.nth(3)
    expect(ok.locator(".board-verdict-head")).to_have_text("Judge ok")
    expect(ok.locator(".board-verdict-facts")).to_have_text(
        "8 shots, phone and desktop, light and dark · gate PASS · +188 −" + "4")
    expect(ok.locator(".board-verdict-quote")).to_have_text("Matches all 4 criteria.")
    expect(ok.locator(".board-verdict-btn")).to_have_count(0)
    expect(doubt.locator(".board-verdict-head")).to_have_text("Judge: 1 doubt")
    expect(doubt.locator(".board-verdict-btn")).to_have_text(["Open proof", "Looks fine", "File a fix"])
    expect(unjudged.locator(".board-verdict-head")).to_have_text("Not judged")
    expect(unjudged.locator(".board-verdict-reason")).to_have_text("the model hub did not answer")
    expect(missing.locator(".board-verdict")).to_have_count(0)
    expect(missing.locator(".board-proof-none")).to_have_text("no proof")
    # The verdict takes its own line under the row's title, the row's full width.
    widths = stable_eval(doubt, "li => [li.getBoundingClientRect().width,"
                                " li.querySelector('.board-verdict').getBoundingClientRect().width]")
    assert widths[1] >= widths[0] - 24

    # File a fix opens a pre-filled sheet; nothing is filed until its button.
    doubt.locator(".board-verdict-btn", has_text="File a fix").click()
    sheet = authed_page.locator("#proofFixDialog")
    expect(sheet).to_be_visible()
    expect(authed_page.locator("#proofFixTitle")).to_have_value(
        "Fix: Faint fragment beside the button on the phone shot")
    expect(authed_page.locator("#proofFixBody")).to_have_value(re.compile(r"PR #42, which closed #32"))
    assert filed == []
    authed_page.locator("#proofFixFile").click()
    expect(sheet).not_to_be_visible()
    assert [f["repo"] for f in filed] == ["demo-project"]

    # Looks fine records the owner's call and the row stops asking.
    doubt.locator(".board-verdict-btn", has_text="Looks fine").click()
    # The next poll carries the stored call, as the server's would.
    payload["columns"]["done"][1]["verdict"]["accepted_at"] = "2026-12-03T10:00:00Z"
    _mock_board(authed_page, payload)
    expect(doubt.locator(".board-verdict-head")).to_have_text("Looks fine, your call (1 doubt set aside)")
    expect(doubt.locator(".board-verdict-btn")).to_have_count(0)
    assert accepted == ["POST"]

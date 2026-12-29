"""Board Done lane: Issue / PR / Proof actions, the "no proof" gap and the proof judge's verdict."""

from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone

import pytest
from playwright.sync_api import Locator, Page, expect

from tests.e2e._surface import surface
from tests.e2e.board._support import (
    _board_payload,
    _iso_utc,
    _mock_board,
    _open_board,
    _unfold,
)
from tests.e2e.fixtures.usage_events import capture_taps
from tests.e2e.fixtures.waits import stable_eval, wait_until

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


def _verdict(state: str, **extra) -> dict:
    return {"state": state, "shots": 8, "matrix": "phone and desktop, light and dark",
            "gate": "PASS", "additions": 188, "deletions": 4, "issue": 1, **extra}


DOUBT = "Faint fragment beside the button on the phone shot"


def _check_verdicts(page: Page, payload: dict) -> None:
    """The proof judge's verdict rows: ok, a doubt with its three buttons, not judged.

    Filing a fix and Looks fine each answer every doubt on their row, so the
    row leaves; the mock drops it from the next poll, as the server does.
    """
    filed: list = []
    accepted: list = []

    def file_issue(route) -> None:
        filed.append(route.request.post_data_json)
        route.fulfill(status=200, content_type="application/json", body=json.dumps({
            "repo": "demo-project", "url": "https://example.invalid/issues/9",
            "number": 9, "recorded": True, "chief": "sent"}))

    def accept(route) -> None:
        accepted.append(route.request.method)
        body = _verdict("doubt", doubts=[DOUBT], accepted_at="2026-12-03T10:00:00Z")
        route.fulfill(status=200, content_type="application/json",
                      body=json.dumps({"verdict": body}))

    def leaves(number: int, title: str) -> None:
        payload["columns"]["done"] = [c for c in payload["columns"]["done"] if c["number"] != number]
        _mock_board(page, payload)
        expect(rows.filter(has_text=title)).to_have_count(0)

    page.route(re.compile(r".*/api/board/issues/file$"), file_issue)
    page.route(re.compile(r".*/api/board/proof/demo-project/44/accept$"), accept)
    rows = page.locator("#boardColDone li.board-item")
    ok, doubt, unjudged = rows.nth(3), rows.nth(4), rows.nth(5)
    expect(ok.locator(".board-verdict-head")).to_have_text("Judge ok")
    expect(ok.locator(".board-verdict-facts")).to_have_text(
        "8 shots, phone and desktop, light and dark · gate PASS · +188 −" + "4")
    expect(ok.locator(".board-verdict-quote")).to_have_text("Matches all 4 criteria.")
    expect(ok.locator(".board-verdict-btn")).to_have_count(0)
    expect(doubt.locator(".board-verdict-head")).to_have_text("Judge: 1 doubt")
    expect(doubt.locator(".board-verdict-btn")).to_have_text(["Open proof", "Looks fine", "File a fix"])
    expect(doubt.locator('[data-row-action="decision"]')).to_have_text(["Looks fine", "File a fix"])
    merged = rows.filter(has_text="merged over a doubt")
    expect(merged.locator(".board-verdict-head")).to_have_text("Merged with 1 open doubt")
    expect(merged.locator(".board-verdict-btn")).to_have_text(["Open proof", "Looks fine", "File a fix"])
    colours = [stable_eval(row.locator(".board-verdict-head"), "el => getComputedStyle(el).color")
               for row in (doubt, merged)]
    assert colours[0] != colours[1], f"both doubt headings are {colours[0]}"
    expect(unjudged.locator(".board-verdict-head")).to_have_text("Not judged")
    expect(unjudged.locator(".board-verdict-reason")).to_have_text("the model hub did not answer")
    # The verdict takes its own line under the row's title, the row's full width.
    widths = stable_eval(doubt, "li => [li.getBoundingClientRect().width,"
                                " li.querySelector('.board-verdict').getBoundingClientRect().width]")
    assert widths[1] >= widths[0] - 24

    # File a fix opens a pre-filled sheet; nothing is filed until its button.
    doubt.locator(".board-verdict-btn", has_text="File a fix").click()
    sheet = page.locator("#proofFixDialog")
    expect(sheet).to_be_visible()
    # A short title in the closed issue's area; the doubt itself is in the body.
    expect(page.locator("#proofFixTitle")).to_have_value(
        "Board: Faint fragment beside the button on the phone shot")
    expect(page.locator("#proofFixTitle")).to_have_attribute("maxlength", "72")
    expect(page.locator("#proofFixBody")).to_have_value(re.compile(r"PR #42, which closed #32"))
    # The body is as tall as its text, so the sheet is the one thing that scrolls.
    hidden = page.locator("#proofFixBody").evaluate("el => el.scrollHeight - el.clientHeight")
    assert hidden <= 1, f"{hidden}px of the body scroll inside their own box"
    surface(page, "board.proof-fix-sheet")
    assert filed == []
    page.locator("#proofFixFile").click()
    expect(sheet).not_to_be_visible()
    # The server tells the chief and marks the doubt from the row it names.
    assert [(f["repo"], f["proof"]) for f in filed] == [("demo-project", {"pr": 42, "issue": 32})]
    leaves(32, "judged with a doubt")

    # Looks fine records the owner's call, and that row leaves too.
    merged.locator(".board-verdict-btn", has_text="Looks fine").click()
    leaves(34, "merged over a doubt")
    assert accepted == ["POST"]


def _check_tap_target(button: Locator) -> None:
    """44px: a surface button paints at 36px and its tap area reaches 4px past each edge."""
    # The Board re-renders its rows on every poll: read the box off the live node.
    hit = stable_eval(button, "el => { el.scrollIntoView({block: 'center'});"
                              " const r = el.getBoundingClientRect(), x = r.left + r.width / 2;"
                              " return { w: r.width, own: [r.top - 3.5, r.bottom + 3.5]"
                              ".map(y => document.elementFromPoint(x, y) === el) }; }")
    assert hit["own"] == [True, True] and hit["w"] >= 44


@pytest.mark.iphone
def test_done_rows_show_proof_no_proof_or_nothing_and_the_judges_verdict(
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
    judged = {"proof": "available", "pr_url": "https://example.invalid/pull/1"}
    payload["columns"]["done"] += [
        _closed(31, "judged clean", now - timedelta(minutes=16), proof_pr=41, pr=41, **judged,
                verdict=_verdict("ok", summary="Matches all 4 criteria.")),
        _closed(32, "Board: judged with a doubt", now - timedelta(minutes=17), proof_pr=42, pr=42, **judged,
                verdict=_verdict("doubt", doubts=[DOUBT])),
        _closed(33, "not judged", now - timedelta(minutes=18), proof_pr=43, pr=43, **judged,
                verdict=_verdict("not_judged", reason="the model hub did not answer")),
        _closed(34, "merged over a doubt", now - timedelta(minutes=19), proof_pr=44, pr=44, **judged,
                verdict=_verdict("doubt-unresolved", doubts=[DOUBT])),
    ]
    _mock_board(authed_page, payload)
    fetched: list = []

    def serve_report(route) -> None:
        fetched.append(route.request.url)
        route.fulfill(status=200, content_type="text/html", body=REPORT)

    authed_page.route(re.compile(r".*/api/board/proof/demo-project/21$"), serve_report)
    authed_page.set_viewport_size({"width": 390, "height": 844})
    sent = capture_taps(authed_page)
    _open_board(authed_page, base_url)

    rows = authed_page.locator("#boardColDone li.board-item")
    expect(rows).to_have_count(7)
    # A verdict in a folded lane has not been shown yet.
    assert sent("board.verdict-shown") == []
    _unfold(authed_page, "boardColDone")
    wait_until(authed_page, lambda: len(sent("board.verdict-shown")) == 4,
               "one shown event per judged row", interval_ms=100)
    with_report, without, plain = rows.nth(0), rows.nth(1), rows.nth(2)
    # A row with no stored report has no verdict; "no proof" stays its own chip.
    expect(without.locator(".board-verdict")).to_have_count(0)
    expect(with_report.locator(".board-proof-chip")).to_have_text("Proof")
    expect(without.locator(".board-proof-none")).to_have_text("no proof")
    expect(without.locator(".board-proof-chip")).to_have_count(0)
    expect(plain.locator(".board-proof-chip, .board-proof-none, .board-done-pr")).to_have_count(0)
    # PR once a merged PR is known, Proof only with a stored report; the issue is the row's tap.
    expect(with_report.locator(".board-done-action")).to_have_text(["Pull request", "Proof"])
    expect(without.locator(".board-done-action")).to_have_text(["Pull request"])
    expect(plain.locator(".board-done-action")).to_have_count(0)
    # Reading the board fetched no report: it is read on tap only.
    assert fetched == []

    button = with_report.locator(".board-proof-chip")
    _check_tap_target(button)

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
    # The title keeps a readable stretch of its one line; PR and Proof give way.
    for width in (390, 1440):
        authed_page.set_viewport_size({"width": width, "height": 844})
        title = stable_eval(with_report, "li => li.querySelector('.action-row-title').clientWidth")
        assert title >= 200, f"title is {title}px wide at {width}px"
    # The desktop grid's column is narrow: the meta line is whole there too.
    authed_page.set_viewport_size({"width": 1280, "height": 900})
    if authed_page.evaluate("matchMedia('(min-width: 1100px) and (pointer: fine)').matches"):
        cut = stable_eval(with_report.locator(".action-row-meta-text"), "el => el.scrollWidth - el.clientWidth")
        assert cut <= 0, f"the meta line is cut by {cut}px on the desktop grid"
    authed_page.set_viewport_size({"width": 390, "height": 844})
    _check_verdicts(authed_page, payload)
    # Through every repaint since, once per card.
    assert sent("board.verdict-shown") == ["board.verdict-shown"] * 4

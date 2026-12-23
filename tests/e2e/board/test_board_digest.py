"""The Board's morning digest card: its counts and their lists, Answer, an unread source, being read, and counted as shown.

Hermetic: /api/board is a made-up payload with a ``digest`` section, and the
read stamp and the answer sheet's send are captured.
"""

from __future__ import annotations

import re

import pytest
from playwright.sync_api import Page, expect

from tests.e2e._surface import surface
from tests.e2e.board._chief_support import (
    _QUESTIONS,
    _board_payload,
    _capture_chief_input,
    _mock_board,
    _plan_with,
    _route_plan_from,
)
from tests.e2e.board._support import _open_board, _route_board_from
from tests.e2e.fixtures.usage_events import capture_taps

pytestmark = pytest.mark.smoke

_NIGHTLY_RED = {
    "kind": "ci", "repo": "demo-repo", "state": "failed", "workflow": "nightly-mac", "run_id": 7,
    "run_url": "https://github.com/octo/demo-repo/actions/runs/7", "age_seconds": 3600, "error": None,
}


def _entry(number: int) -> dict:
    return {"ts": "2026-11-14T01:00:00Z", "ref": f"demo-repo#{number}", "text": f"made-up change {number}",
            "ref_url": f"https://github.com/octo/demo-repo/issues/{number}"}


def _payload(morning: str) -> dict:
    payload = _board_payload(with_chief=True)
    payload["columns"]["other"] = [dict(_NIGHTLY_RED)]
    payload["ci"] = {"available": True, "error": None}
    payload["digest"] = {
        "show": True, "morning": morning,
        "journal": {"state": "ok", "reason": "", "merged": [_entry(12), _entry(13)], "failed": []},
    }
    return payload


def _serve_reads(page: Page) -> list:
    reads: list = []

    def _read(route):
        reads.append(route.request.method)
        route.fulfill(json={"read_at": "2026-11-14T08:00:00Z"})

    page.route(re.compile(r".*/api/board/digest/read$"), _read)
    return reads


def test_digest_counts_open_their_lists_and_a_read_card_stays_gone(
    authed_page: Page, base_url: str, tmp_path
) -> None:
    page = authed_page
    current = {"body": _payload("2026-11-14")}
    _mock_board(page, current["body"])
    _route_board_from(page, current)
    _route_plan_from(page, {"plan": _plan_with(tmp_path, _QUESTIONS)})
    _capture_chief_input(page)
    reads = _serve_reads(page)
    sent = capture_taps(page)
    _open_board(page, base_url)

    card = page.locator("#boardDigest")
    counts = card.locator(".board-digest-count:visible")
    # A known zero (failed) is left out; the sessions count is Claude's turn's.
    expect(counts).to_have_text(["2 merged", "1 nightly red (demo-repo)", "2 sessions running"])
    expect(page.locator("#boardColClaude .board-count")).to_have_text("2")
    expect(card.locator(".board-digest-head")).to_have_text("For you (3)")
    expect(card.locator(".board-digest-line").first).to_have_text("fleet-config: Approve the plans")
    surface(page, "board.digest")

    counts.first.click()
    merged = page.locator('#boardColDone [data-kind="merged"]')
    expect(merged).to_be_visible()
    expect(merged.locator(".board-digest-entry")).to_have_count(2)

    # An unread source says so, with why, never zero.
    current["body"] = _payload("2026-11-14")
    current["body"]["ci"] = {"available": False, "error": None}
    page.locator("#tabBoard").click()
    expect(counts.nth(1)).to_have_text("CI ?")
    expect(card.locator(".board-digest-unknown")).to_have_text("CI: not checked yet")

    # A submitted answer reads the card; a poll still offering it keeps it hidden.
    card.get_by_role("button", name="Answer 3").click()
    dialog = page.locator("#chiefAnswersDialog")
    expect(dialog.locator(".chief-answer")).to_have_count(3)
    dialog.locator("#chiefAnswersDone").click()
    expect(card).to_be_hidden()
    dialog.locator("#chiefAnswersClose").click()
    page.locator("#tabBoard").click()
    expect(card).to_be_hidden()
    expect(merged).to_have_count(0)
    assert reads == ["POST"], reads
    # Shown is counted once for the morning, through every repaint and a reload.
    assert sent("board.digest-shown") == ["board.digest-shown"]
    page.reload(wait_until="domcontentloaded")
    expect(card).to_be_visible()
    assert sent("board.digest-shown") == ["board.digest-shown"]

    # The next morning's card is offered again, and Dismiss reads it.
    current["body"] = _payload("2026-11-15")
    page.locator("#tabBoard").click()
    expect(card).to_be_visible()
    card.get_by_role("button", name="Dismiss").click()
    expect(card).to_be_hidden()
    assert reads == ["POST", "POST"], reads

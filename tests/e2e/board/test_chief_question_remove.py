"""Remove question: a moot chief question leaves the Board with no chief turn (#3268)."""

from __future__ import annotations

import re

import pytest
from playwright.sync_api import Page, expect

from tests.e2e import _fake_clock
from tests.e2e.board._chief_support import (
    _QUESTIONS,
    _board_payload,
    _capture_chief_input,
    _mock_board,
    _open_board,
    _plan_with,
    _route_plan_from,
    _route_voice,
)
from tests.e2e.fixtures.waits import flush_requests
from tests.e2e.life_os.test_life_os_conversation_list import _SWIPE

pytestmark = pytest.mark.smoke

# question-dismiss.js UNDO_MS: the removal is written once the Undo toast runs out.
_UNDO_MS = 6000
_STAMP = "2026-09-27T09:00:00Z"
# board-answers.js ARM_MS: a first tap on the trash only arms it for this long.
_ARM_MS = 4000
# Past the Board's poll period.
_POLL_MS = 6000


def _remove_twice(block) -> None:
    """Arm the block's trash with one tap, then confirm with a second."""
    trash = block.locator(".chief-answer-remove")
    trash.click()
    expect(trash).to_have_attribute("aria-label", "Confirm delete")
    trash.click()


def _route_dismiss(page: Page, current: dict, tmp_path, refused: tuple = ()) -> list:
    """Stub the dismiss route as fleet-config's verb answers it: a question in
    ``refused`` is stale (409), any other leaves the served plan. Returns
    ``(question id, body)`` per request."""
    calls: list = []

    def _dismiss(route):
        qid = route.request.url.rsplit("/", 2)[-2]
        calls.append((qid, route.request.post_data_json))
        if qid in refused:
            route.fulfill(status=409, json={"detail": "The chief changed its questions since this was shown"})
            return
        left = [q for q in current["waiting"] if q.get("id") != qid]
        current["waiting"] = left
        current["plan"] = _plan_with(tmp_path, left, updated_at="2026-09-27T09:05:00Z")
        route.fulfill(json={"dismissed": True, "updated_at": "2026-09-27T09:05:00Z"})

    page.route(re.compile(r".*/api/board/chief/questions/[^/]+/dismiss$"), _dismiss)
    return calls


def test_remove_question_undo_then_write_with_no_chief_message(
    authed_page: Page, base_url: str, tmp_path
) -> None:
    """Remove question hides the block and its Board row at once behind an Undo toast; Undo
    brings it back and writes nothing. Left alone, the removal is written once, carrying the
    plan stamp the sheet showed, and the chief is sent no message. A question with no id of the
    chief's has no Remove. A plan the chief rewrote since refuses, and the question comes back
    with the reason."""
    page = authed_page
    _fake_clock.install(page)
    current = {"waiting": list(_QUESTIONS)}
    current["plan"] = _plan_with(tmp_path, current["waiting"], updated_at=_STAMP)
    _mock_board(page, _board_payload(with_chief=True))
    _route_plan_from(page, current)
    _route_voice(page, False)
    chief_posts = _capture_chief_input(page)
    calls = _route_dismiss(page, current, tmp_path, refused=("q-days",))
    with page.expect_response(re.compile(r".*/api/status$")):
        _open_board(page, base_url)

    rows = page.locator("#boardChiefPlan .board-plan-waiting")
    expect(rows).to_have_count(3)
    page.locator("#boardChiefPlan .board-plan-answer").click()
    dialog = page.locator("#chiefAnswersDialog")
    blocks = dialog.locator(".chief-answer")
    expect(blocks).to_have_count(3)
    # The old text-only item has no id, so nothing could remove only it.
    expect(dialog.locator(".chief-answer-remove")).to_have_count(2)
    expect(blocks.nth(2).locator(".chief-answer-remove")).to_have_count(0)

    first = blocks.nth(0).locator(".tr-ask-question")
    expect(first).to_have_text("Approve the four plans?")
    # The trash sits at the right end of the Other row, after the paperclip.
    expect(blocks.nth(0).locator(".tr-ask-other > :last-child")).to_have_class(re.compile(r"chief-answer-remove"))
    trash = blocks.nth(0).locator(".chief-answer-remove")
    expect(trash).to_have_attribute("aria-label", "Remove question")
    # One tap only arms; the timeout and a tap elsewhere both disarm.
    trash.click()
    expect(trash).to_have_attribute("aria-label", "Confirm delete")
    expect(blocks.nth(0).locator(".tr-ask-remove-tip")).to_be_visible()
    expect(blocks).to_have_count(3)
    _fake_clock.advance(page, _ARM_MS + 500)
    expect(trash).to_have_attribute("aria-label", "Remove question")
    trash.click()
    expect(trash).to_have_attribute("aria-label", "Confirm delete")
    first.click()
    expect(trash).to_have_attribute("aria-label", "Remove question")
    expect(blocks).to_have_count(3)
    assert calls == [], "arming writes nothing"

    _remove_twice(blocks.nth(0))
    expect(blocks).to_have_count(2)
    expect(rows).to_have_count(2)
    toast = dialog.locator("#chiefAnswersToast")
    expect(toast).to_contain_text("Question removed")
    toast.get_by_role("button", name="Undo").click()
    expect(blocks).to_have_count(3)
    expect(first).to_have_text("Approve the four plans?")
    expect(rows).to_have_count(3)
    _fake_clock.advance(page, _UNDO_MS + 500)
    assert calls == [], "an Undo writes nothing"

    _remove_twice(blocks.nth(0))
    expect(blocks).to_have_count(2)
    _fake_clock.advance(page, _UNDO_MS + 500)
    expect(rows).to_have_count(2)
    assert calls == [("q-plans", {"updated_at": _STAMP})], calls

    # q-days is now first; the stub refuses it as stale.
    expect(blocks.nth(0).locator(".tr-ask-question")).to_have_text("Which days work?")
    _remove_twice(blocks.nth(0))
    expect(blocks).to_have_count(1)
    _fake_clock.advance(page, _UNDO_MS + 500)
    expect(blocks).to_have_count(2)
    expect(toast).to_contain_text("changed its questions")
    expect(rows).to_have_count(2)
    # The page's own removal moved the plan stamp, and q-days is asked unchanged in that newer
    # plan, so it is guarded by the newer stamp, not the one the sheet opened on.
    assert calls[1] == ("q-days", {"updated_at": "2026-09-27T09:05:00Z"}), calls
    assert chief_posts == [], "removing a question sends the chief nothing"

    # A row resting open on its swipe pane outlives the poll that changes the plan.
    dialog.locator("#chiefAnswersClose").click()
    expect(dialog).to_be_hidden()
    out = page.evaluate(_SWIPE, {"index": 0, "dx": -100, "type": "touch",
                                 "rows": "#boardChiefPlan .board-plan-waiting"})
    assert out["after"] == "trailing", out
    current["waiting"] = current["waiting"][:1]
    current["plan"] = _plan_with(tmp_path, current["waiting"], updated_at="2026-09-27T09:10:00Z")
    with page.expect_response(re.compile(r".*/api/board/chief-plan$")):
        page.clock.run_for(_POLL_MS)
    flush_requests(page)
    expect(rows).to_have_count(2)
    expect(rows.first).to_have_attribute("data-swipe", "trailing")
    # A tap elsewhere closes it, and the next poll draws.
    page.locator("body").dispatch_event("pointerdown")
    _fake_clock.advance(page, _POLL_MS)
    expect(rows).to_have_count(1)

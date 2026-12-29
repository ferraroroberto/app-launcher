"""The Board plan card: a lane's waiting plan answered from its row.

Hermetic: /api/board is a made-up payload with one lane waiting on its plan
picker and one detached lane, and the plan-picker read and plan-answer send
are mocked per step on a jumped clock.
"""

from __future__ import annotations

import json as _json
import re

import pytest
from playwright.sync_api import Page, expect

from tests.e2e import _fake_clock
from tests.e2e._surface import surface
from tests.e2e.board._support import _board_payload, _mock_board, _open_board
from tests.e2e.fixtures.waits import wait_until

pytestmark = pytest.mark.smoke

_PLAN = "\n".join([
    "# Morning digest card", "",
    "1. Build the digest from the journal", "2. Show it once after 05:00",
    "3. Tests and proof at 390 px", "4. Docs", "5. Ship",
])
_SHOWING = {
    "available": True, "showing": True, "answerable": True, "reason": None, "cursor": 1,
    "options": [
        {"n": 1, "label": "Yes, and switch to bypass permissions", "kind": "approve"},
        {"n": 2, "label": "Yes, manually approve edits", "kind": "approve"},
        {"n": 3, "label": "Tell Claude what to change", "kind": "feedback"},
    ],
    "plan": _PLAN, "plan_source": "file", "plan_truncated": False, "resume_picker": False,
}
_GONE = {"available": True, "showing": False, "answerable": False, "reason": "not_showing",
         "options": [], "cursor": None, "plan": None, "plan_source": None,
         "plan_truncated": False, "resume_picker": False}


def _lane(sid: str, kind: str) -> dict:
    return {"session_id": sid, "kind": kind, "agent": "claude",
            "project_dir": "<root>/demo-repo", "name": "demo-repo", "alive": True,
            "started_at": "2026-07-02T11:30:00Z", "live_title": f"demo lane {sid}",
            "prompt_title": "", "project": "demo-repo", "status": "awaiting-decision",
            "decision": "plan", "model": "sonnet", "age_seconds": 240}


def _serve(page: Page, current: dict, reads: list, answers: list) -> None:
    page.route(re.compile(r".*/api/claude-code/sessions/s-plan/plan-picker$"), lambda route: (
        reads.append(1),
        route.fulfill(status=200, content_type="application/json", body=_json.dumps(current["picker"])),
    ))

    def answer(route):
        answers.append(route.request.post_data_json)
        status, body = current["answer"]
        route.fulfill(status=status, content_type="application/json", body=_json.dumps(body))

    page.route(re.compile(r".*/api/claude-code/sessions/s-plan/plan-answer$"), answer)


def _tick_until(page: Page, reads: list, card, text: str) -> None:
    """Jump the 2 s pickup read one at a time until the card says ``text``:
    each read arms the next only once it has landed."""
    for _ in range(12):
        if text in (card.text_content() or ""):
            return
        seen = len(reads)
        _fake_clock.advance(page, 2000)
        wait_until(page, lambda seen=seen: len(reads) > seen, "the pickup read")
    expect(card).to_contain_text(text)


def _assert_readable_in_a_narrow_lane(card, detached) -> None:
    """A live button never wears the disabled look, and no label wraps."""
    look = "b => [getComputedStyle(b).color, getComputedStyle(b).backgroundColor].join()"
    for name in ("Refine…", "Stop"):
        live = card.get_by_role("button", name=name).evaluate(look)
        assert live != detached.get_by_role("button", name=name).evaluate(look), f"{name} looks disabled"
    wrapped = card.locator(".board-plan-gate-more, .board-plan-gate-actions button").evaluate_all(
        "els => els.filter(n => { const r = document.createRange(); r.selectNodeContents(n);"
        " return new Set([...r.getClientRects()].map(c => Math.round(c.top))).size !== 1"
        " || n.scrollWidth > n.clientWidth; }).map(n => n.textContent)"
    )
    assert wrapped == [], f"labels wrapped: {wrapped}"


def test_plan_card_answers_a_lane_and_waits_for_the_pickup(
    authed_page: Page, base_url: str, browser_name: str
) -> None:
    if browser_name != "chromium":
        pytest.skip("measures the desktop grid's narrow lane; the WebKit projection is the iPhone")
    page = authed_page
    page.set_viewport_size({"width": 1280, "height": 900})
    payload = _board_payload()
    payload["columns"]["your_turn"] = [_lane("s-plan", "pty"), _lane("s-det", "remote")]
    current = {"picker": dict(_SHOWING), "answer": (200, {"ok": True, "delivered": "unconfirmed"})}
    reads: list = []
    answers: list = []
    _fake_clock.install(page)
    _mock_board(page, payload)
    _serve(page, current, reads, answers)
    _open_board(page, base_url)

    lanes = page.locator('.board-list[data-col="your_turn"]')
    card = lanes.locator('li[data-session-id="s-plan"] [data-surface="board.plan-gate"]')
    expect(card).to_have_attribute("data-delivery", "ready")
    expect(card).to_contain_text("Plan ready")
    expect(card).to_contain_text("sonnet")
    surface(page, "board.plan-gate")
    expect(card.locator(".board-plan-gate-steps li")).to_have_text([
        "Build the digest from the journal", "Show it once after 05:00", "Tests and proof at 390 px",
    ])
    expect(card).to_contain_text("+ 2 more steps")
    expect(card).to_contain_text("Yes, and switch to bypass permissions")

    expect(card.locator('[data-row-action="decision"]')).to_have_text(["Approve", "Refine…", "Stop"])

    # A detached lane: the card, its buttons off, and why.
    detached = lanes.locator('li[data-session-id="s-det"] [data-surface="board.plan-gate"]')
    expect(detached).to_contain_text("PC console")
    for name in ("Approve", "Refine…", "Stop"):
        expect(detached.get_by_role("button", name=name)).to_be_disabled()
    _assert_readable_in_a_narrow_lane(card, detached)

    # The head's open button shows the whole plan in the viewer.
    card.get_by_role("button", name="Open the whole plan").click()
    expect(page.locator("#htmlViewer")).to_contain_text("Ship")
    page.locator("#htmlViewerClose").click()

    # Approve: the first Yes, then "approved" only once the picker has left the screen.
    card.get_by_role("button", name="Approve").click()
    wait_until(page, lambda: len(answers) == 1, "the approve send")
    assert answers[0] == {"option": 1, "label": "Yes, and switch to bypass permissions", "feedback": None}
    expect(card).to_have_attribute("data-delivery", "sent")
    current["picker"] = dict(_GONE)
    _tick_until(page, reads, card, "Approved, lane building")
    expect(card).to_have_attribute("data-delivery", "confirmed")

    # The lane's next plan: Stop goes through the feedback field, and a picker
    # that stays up is never read as taken; Retry reads the screen afresh.
    current["picker"] = dict(_SHOWING)
    _fake_clock.advance(page, 8000)
    expect(card).to_have_attribute("data-delivery", "ready")
    card.get_by_role("button", name="Stop").click()
    wait_until(page, lambda: len(answers) == 2, "the stop send")
    assert answers[1]["option"] == 3 and "Do not proceed" in answers[1]["feedback"]
    _tick_until(page, reads, card, "Not confirmed")
    expect(card).to_have_attribute("data-delivery", "unconfirmed")
    card.get_by_role("button", name="Retry").click()
    expect(card).to_have_attribute("data-delivery", "ready")
    assert len(answers) == 2

    # Refine… sends the note; a send the server refuses keeps its reason on the card.
    current["answer"] = (409, {"detail": "The plan's options changed on the terminal: nothing was sent"})
    card.get_by_role("button", name="Refine…").click()
    sheet = page.locator('[data-surface="board.plan-refine-sheet"]')
    expect(sheet.locator(".composer-mic")).to_be_visible()
    expect(sheet.locator(".composer-image")).to_be_visible()
    expect(sheet.get_by_role("button", name="Send back")).to_be_disabled()
    surface(page, "board.plan-refine-sheet")
    sheet.locator("textarea").fill("split step 3")
    sheet.get_by_role("button", name="Send back").click()
    expect(sheet).to_be_hidden()
    wait_until(page, lambda: len(answers) == 3, "the refine send")
    assert answers[2] == {"option": 3, "label": "Tell Claude what to change", "feedback": "split step 3"}
    expect(card).to_have_attribute("data-delivery", "failed")
    expect(card).to_contain_text("options changed")
    expect(card.get_by_role("button", name="Retry")).to_be_visible()

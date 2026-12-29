"""The Board permission card: a prompt on one of your own sessions answered
from its row.

Hermetic: /api/board is a made-up payload with one session stopped on a
permission prompt and one whose prompt the launcher can't read, and the
prompt read and answer send are mocked per step on a jumped clock.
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

_TEXT = 'Run shell command\n│ python -c "print(11)"\nRule Bash says to ask.'
_SHOWING = {
    "available": True, "showing": True, "recognised": True, "answerable": True, "reason": None,
    "title": "Bash command", "text": _TEXT, "question": "Do you want to proceed?",
    "options": [{"n": 1, "label": "Yes"}, {"n": 2, "label": "No"}],
    "allow": {"n": 1, "label": "Yes"}, "deny": {"n": 2, "label": "No"},
}
_UNREAD = {**_SHOWING, "recognised": False, "answerable": False, "allow": None, "deny": None}
_GONE = {"available": True, "showing": False, "recognised": False, "answerable": False,
         "reason": "not_showing", "title": "", "text": "", "question": "", "options": [],
         "allow": None, "deny": None}


def _session(sid: str) -> dict:
    return {"session_id": sid, "kind": "pty", "agent": "claude",
            "project_dir": "<root>/demo-repo", "name": "demo-repo", "alive": True,
            "started_at": "2026-07-02T11:30:00Z", "live_title": f"House assistant {sid}",
            "prompt_title": "", "project": "demo-repo", "status": "awaiting-decision",
            "decision": "permission", "model": "sonnet", "age_seconds": 60}


def _serve(page: Page, current: dict, reads: list, answers: list) -> None:
    page.route(re.compile(r".*/api/claude-code/sessions/s-perm/permission-prompt$"), lambda route: (
        reads.append(1),
        route.fulfill(status=200, content_type="application/json", body=_json.dumps(current["prompt"])),
    ))
    page.route(re.compile(r".*/api/claude-code/sessions/s-odd/permission-prompt$"), lambda route: (
        route.fulfill(status=200, content_type="application/json", body=_json.dumps(_UNREAD))
    ))

    def answer(route):
        answers.append(route.request.post_data_json)
        status, body = current["answer"]
        route.fulfill(status=status, content_type="application/json", body=_json.dumps(body))

    page.route(re.compile(r".*/api/claude-code/sessions/s-perm/permission-answer$"), answer)


def _tick_until(page: Page, reads: list, card, text: str) -> None:
    """Jump the 2 s pickup read one at a time until the card says ``text``."""
    for _ in range(12):
        if text in (card.text_content() or ""):
            return
        seen = len(reads)
        _fake_clock.advance(page, 2000)
        wait_until(page, lambda seen=seen: len(reads) > seen, "the pickup read")
    expect(card).to_contain_text(text)


@pytest.mark.iphone
def test_permission_card_allows_once_and_waits_for_the_prompt_to_go(
    authed_page: Page, base_url: str
) -> None:
    page = authed_page
    payload = _board_payload()
    payload["columns"]["your_turn"] = [_session("s-perm"), _session("s-odd")]
    current = {"prompt": dict(_SHOWING), "answer": (200, {"ok": True, "delivered": "unconfirmed"})}
    reads: list = []
    answers: list = []
    _fake_clock.install(page)
    _mock_board(page, payload)
    _serve(page, current, reads, answers)
    _open_board(page, base_url)

    lanes = page.locator('.board-list[data-col="your_turn"]')
    card = lanes.locator('li[data-session-id="s-perm"] [data-surface="board.permission-gate"]')
    expect(card).to_have_attribute("data-delivery", "ready")
    expect(card).to_contain_text("permission")
    expect(card).to_contain_text("Your session")
    expect(card.locator(".board-permission-gate-text")).to_have_text(_TEXT)
    expect(card).to_contain_text("Do you want to proceed?")
    surface(page, "board.permission-gate")

    # Every action keeps its label on one line: at the projection's own width,
    # then in the narrow lanes of a desktop grid.
    for width in (page.viewport_size["width"], 1100, 1280):
        page.set_viewport_size({"width": width, "height": 900})
        wrapped = card.locator(".board-plan-gate-actions button").evaluate_all(
            "els => els.filter(b => { const r = document.createRange(); r.selectNodeContents(b);"
            " return r.getClientRects().length !== 1 || b.scrollWidth > b.clientWidth; })"
            ".map(b => b.textContent)"
        )
        assert wrapped == [], f"at {width}px these buttons do not fit: {wrapped}"

    # On a phone the answers share a row rather than stacking at full width.
    page.set_viewport_size({"width": 390, "height": 844})
    tops = [card.get_by_role("button", name=n).bounding_box()["y"] for n in ("Allow once", "Deny")]
    assert abs(tops[0] - tops[1]) < 1, f"Allow once and Deny stacked: {tops}"

    expect(card.locator('[data-row-action="decision"]')).to_have_text(["Allow once", "Deny"])

    # A prompt the launcher can't read: it needs you, with Open session only.
    odd = lanes.locator('li[data-session-id="s-odd"] [data-surface="board.permission-gate"]')
    expect(odd).to_contain_text("Needs you")
    expect(odd.get_by_role("button", name="Allow once")).to_have_count(0)
    expect(odd.get_by_role("button", name="Open session")).to_be_enabled()

    # Allow once: the Yes option, with the prompt it was for; confirmed only
    # once that prompt has left the screen.
    card.get_by_role("button", name="Allow once").click()
    wait_until(page, lambda: len(answers) == 1, "the allow send")
    assert answers[0] == {"answer": "allow", "option": 1, "label": "Yes",
                          "title": "Bash command", "text": _TEXT}
    expect(card).to_have_attribute("data-delivery", "sent")
    current["prompt"] = dict(_GONE)
    _tick_until(page, reads, card, "Allowed once")
    expect(card).to_have_attribute("data-delivery", "confirmed")

    # The next prompt: a Deny the server refuses keeps its reason, with Retry.
    current["prompt"] = dict(_SHOWING)
    current["answer"] = (409, {"detail": "The prompt changed on the terminal: nothing was sent, check it again"})
    _fake_clock.advance(page, 8000)
    expect(card).to_have_attribute("data-delivery", "ready")
    card.get_by_role("button", name="Deny").click()
    wait_until(page, lambda: len(answers) == 2, "the deny send")
    assert answers[1]["answer"] == "deny" and answers[1]["option"] == 2
    expect(card).to_have_attribute("data-delivery", "failed")
    expect(card).to_contain_text("The prompt changed")
    card.get_by_role("button", name="Retry").click()
    expect(card).to_have_attribute("data-delivery", "ready")
    assert len(answers) == 2

    # Open session opens the session's drawer.
    card.get_by_role("button", name="Open session").click()
    expect(lanes.locator('li[data-session-id="s-perm"]')).to_have_class(re.compile(r"\bexpanded\b"))

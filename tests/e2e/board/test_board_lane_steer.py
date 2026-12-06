"""Board drawer e2e: Pause, Continue, Refine and Restart on a lane."""

from __future__ import annotations

import json as _json
import re

import pytest
from playwright.sync_api import Page, expect

from tests.e2e._surface import surface
from tests.e2e.board._support import (
    _board_payload,
    _mock_board,
    _mock_exchange,
    _open_board,
)

pytestmark = pytest.mark.smoke

LANE = {"lane": True, "disabled": None, "restart": None, "pause": None}
DETACHED = "Detached session: steer it from its own console on the PC"
BOARD = re.compile(r".*/api/board(?:\?.*)?$")
CARD = '.board-list[data-col="your_turn"] li.board-item'


def _payload(steer: dict) -> dict:
    payload = _board_payload()
    payload["columns"]["your_turn"][0]["steer"] = steer
    return payload


def _serve(page: Page, steer: dict) -> None:
    body = _json.dumps(_payload(steer))
    page.route(BOARD, lambda r: r.fulfill(status=200, content_type="application/json", body=body))


def _reopen(page: Page, steer: dict):
    """Serve ``steer`` on the card, then close and reopen its drawer on the fresh payload."""
    _serve(page, steer)
    card = page.locator(CARD).first.locator("button.board-card")
    with page.expect_response(BOARD):
        card.click()
    expect(page.locator(".board-drawer")).to_have_count(0)
    card.click()
    return page.locator(".board-drawer .board-steer")


def test_lane_steer_row(authed_page: Page, base_url: str) -> None:
    """One lane's drawer through every steer state.

    A lane shows Pause, Refine and Restart, and Pause posts the action alone
    (the server owns the words); the card then says the pause was sent and
    offers Continue. A pause that failed keeps its reason and offers Pause
    again, the only resend being the owner's tap. Restart asks first, naming
    the session, before it posts. A detached session keeps its buttons, each
    off with the reason, and shows no Restart."""
    page = authed_page
    posts: list = []
    restarts: list = []

    def _steer(route):
        posts.append(_json.loads(route.request.post_data or "{}"))
        # From the send on, the server's payload carries the Pause it recorded.
        _serve(page, {**LANE, "pause": {"state": "sent", "reason": "", "sent_at": 1}})
        route.fulfill(status=200, content_type="application/json", body=_json.dumps(
            {"action": "pause", "delivery": "delivered", "reason": ""}))

    page.route(re.compile(r".*/api/board/sessions/s-wait/steer$"), _steer)
    page.route(re.compile(r".*/api/board/sessions/s-wait/restart$"), lambda route: (
        restarts.append(route.request.url),
        route.fulfill(status=200, content_type="application/json",
                      body=_json.dumps({"restarted": True, "stopped": True})))[1])
    _mock_board(page, _payload(LANE))
    _mock_exchange(page)
    _open_board(page, base_url)
    page.locator(CARD).first.locator("button.board-card").click()

    steer = page.locator(".board-drawer .board-steer")
    expect(steer.locator(".board-steer-actions > button")).to_have_text(["Pause", "Refine", "Restart"])
    surface(page, "board.drawer-steer")
    steer.locator(".board-steer-pause").click()
    expect(steer.locator(".board-steer-continue")).to_be_visible()
    expect(steer.locator(".board-steer-line")).to_have_text(
        "Pause sent. The lane stops at the end of its turn.")
    expect(page.locator(".board-steer-chip").first).to_have_text("pause sent")
    assert posts == [{"action": "pause"}]

    steer = _reopen(page, {**LANE, "pause": {"state": "failed", "reason": "session exited", "sent_at": 1}})
    expect(steer.locator(".board-steer-line")).to_have_text("Pause not delivered: session exited")
    expect(steer.locator(".board-steer-pause")).to_be_visible()
    expect(page.locator(".board-steer-chip").first).to_have_text("pause failed")
    assert len(posts) == 1

    steer.locator(".board-steer-restart").click()
    confirm = page.locator("#confirmDialog")
    expect(confirm).to_be_visible()
    expect(confirm.locator("#confirmDialogTitle")).to_contain_text("Restart")
    assert restarts == []
    # The Board the restart re-reads now has the card as a detached session.
    _serve(page, {"lane": False, "disabled": DETACHED, "restart": DETACHED, "pause": None})
    with page.expect_response(BOARD):
        confirm.locator("#confirmDialogOk").click()
    expect(page.locator(".board-drawer")).to_have_count(0)
    assert len(restarts) == 1

    page.locator(CARD).first.locator("button.board-card").click()
    buttons = page.locator(".board-drawer .board-steer-actions > button")
    expect(buttons).to_have_text(["Pause", "Refine"])
    for i in range(2):
        expect(buttons.nth(i)).to_have_attribute("aria-disabled", "true")
        expect(buttons.nth(i)).to_have_attribute("aria-label", DETACHED)

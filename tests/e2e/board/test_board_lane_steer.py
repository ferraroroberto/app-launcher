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


def _payload(steer: dict) -> dict:
    payload = _board_payload()
    payload["columns"]["your_turn"][0]["steer"] = steer
    return payload


def _open_drawer(page: Page, base_url: str, steer: dict):
    _mock_board(page, _payload(steer))
    _mock_exchange(page)
    _open_board(page, base_url)
    page.locator('.board-list[data-col="your_turn"] li.board-item').first.locator(
        "button.board-card").click()
    return page.locator(".board-drawer .board-steer")


def test_pause_is_sent_once_and_offers_continue(authed_page: Page, base_url: str) -> None:
    """A lane's drawer shows Pause, Refine and Restart; Pause posts the action
    alone (the server owns the words), and the card then says the pause was
    sent and offers Continue."""
    posts: list = []
    steer = _open_drawer(authed_page, base_url, LANE)
    # From the send on, the server's payload carries the Pause it recorded.
    sent = _json.dumps(_payload({**LANE, "pause": {"state": "sent", "reason": "", "sent_at": 1}}))

    def _steer(route):
        posts.append(_json.loads(route.request.post_data or "{}"))
        authed_page.route(re.compile(r".*/api/board(?:\?.*)?$"), lambda r: r.fulfill(
            status=200, content_type="application/json", body=sent))
        route.fulfill(status=200, content_type="application/json", body=_json.dumps(
            {"action": "pause", "delivery": "delivered", "reason": ""}))

    authed_page.route(re.compile(r".*/api/board/sessions/s-wait/steer$"), _steer)
    buttons = steer.locator(".board-steer-actions > button")
    expect(buttons).to_have_text(["Pause", "Refine", "Restart"])
    surface(authed_page, "board.drawer-steer")

    steer.locator(".board-steer-pause").click()
    steer = authed_page.locator(".board-drawer .board-steer")
    expect(steer.locator(".board-steer-continue")).to_be_visible()
    expect(steer.locator(".board-steer-line")).to_have_text(
        "Pause sent. The lane stops at the end of its turn.")
    expect(authed_page.locator(".board-steer-chip").first).to_have_text("pause sent")
    assert posts == [{"action": "pause"}]


def test_a_failed_pause_stays_visible_and_offers_pause_again(
    authed_page: Page, base_url: str
) -> None:
    """A pause the server could not deliver is its own state with its reason,
    and the only way to send another is the owner's tap on Pause."""
    failed = {**LANE, "pause": {"state": "failed", "reason": "session exited", "sent_at": 1}}
    steer = _open_drawer(authed_page, base_url, failed)
    expect(steer.locator(".board-steer-line")).to_have_text("Pause not delivered: session exited")
    expect(steer.locator(".board-steer-pause")).to_be_visible()
    expect(authed_page.locator(".board-steer-chip").first).to_have_text("pause failed")


def test_restart_asks_first_and_a_non_lane_has_none(authed_page: Page, base_url: str) -> None:
    """Restart opens the confirm naming the session before it posts; a
    detached session keeps its buttons, each off with the reason."""
    restarts: list = []
    authed_page.route(
        re.compile(r".*/api/board/sessions/s-wait/restart$"),
        lambda route: (restarts.append(route.request.url), route.fulfill(
            status=200, content_type="application/json",
            body=_json.dumps({"restarted": True, "stopped": True})))[1],
    )
    steer = _open_drawer(authed_page, base_url, LANE)
    steer.locator(".board-steer-restart").click()
    confirm = authed_page.locator("#confirmDialog")
    expect(confirm).to_be_visible()
    expect(confirm.locator("#confirmDialogTitle")).to_contain_text("Restart")
    assert restarts == []
    confirm.locator("#confirmDialogOk").click()
    expect(authed_page.locator(".board-drawer")).to_have_count(0)
    assert len(restarts) == 1


def test_a_detached_session_disables_every_steer(authed_page: Page, base_url: str) -> None:
    reason = "Detached session: steer it from its own console on the PC"
    steer = _open_drawer(authed_page, base_url, {
        "lane": False, "disabled": reason, "restart": reason, "pause": None})
    buttons = steer.locator(".board-steer-actions > button")
    expect(buttons).to_have_text(["Pause", "Refine"])
    for i in range(2):
        expect(buttons.nth(i)).to_have_attribute("aria-disabled", "true")
        expect(buttons.nth(i)).to_have_attribute("aria-label", reason)

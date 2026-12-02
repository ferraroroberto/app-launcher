"""First load never waits on a slow source.

The session list and the Board paint what this device last saw before any
request goes out (``static/shared/boot-snapshot.js``), so a server whose every
read hangs still shows both lists. With nothing to paint, the Board says it is
loading (never every lane at 0) and, past its read budget, that it did not
load. And a reload on the Board tab reads the
Board at boot rather than on its first 5 s poll.
"""

from __future__ import annotations

import json as _json
import re

import pytest
from playwright.sync_api import Page, expect

from tests.e2e import _fake_clock as fake_clock
from tests.e2e.board._support import _board_payload, _mock_board

pytestmark = pytest.mark.smoke

_SNAPSHOT_SESSION = {
    "session_id": "s-snapshot", "kind": "pty", "agent": "claude",
    "project_dir": "E:/automation/demo", "name": "demo", "alive": True,
    "started_at": "2026-07-02T11:56:00Z", "live_title": "",
    "prompt_title": "", "manual_title": "Last known session",
}

# Every read the two lists or boot itself could wait on.
_HUNG = re.compile(
    r".*/api/(config|agents|claude-code/sessions|claude-code/git-status|board"
    r"|board/chief-plan|apps|status|version|rate-limits|jobs)(\?.*)?$")

# Notes, from inside the page, whether the first Board read came from a poll
# tick: the Board's poll is the interval whose callback names fetchBoard.
_SPY_FIRST_BOARD_READ = """(() => {
  const realInterval = window.setInterval;
  window.__inBoardPoll = false;
  window.setInterval = function (fn, ms, ...rest) {
    if (String(fn).includes('fetchBoard')) {
      const tick = fn;
      fn = function () {
        window.__inBoardPoll = true;
        try { return tick.apply(this, arguments); } finally { window.__inBoardPoll = false; }
      };
    }
    return realInterval.call(this, fn, ms, ...rest);
  };
  const realFetch = window.fetch;
  window.__firstBoardReadByPoll = null;
  window.fetch = function (input, ...rest) {
    const url = String(input && input.url ? input.url : input);
    if (/\\/api\\/board(\\?|$)/.test(url) && window.__firstBoardReadByPoll === null) {
      window.__firstBoardReadByPoll = window.__inBoardPoll;
    }
    return realFetch.call(this, input, ...rest);
  };
})();"""


def _seed_now(page: Page, key: str, body: dict) -> None:
    """Write one last-known snapshot from inside the page, stamped with its clock."""
    page.evaluate(
        "([k, b]) => localStorage.setItem(k, JSON.stringify({at: Date.now(), body: b}))",
        ["app-launcher.snapshot.v1." + key, body])


def test_first_load_shows_not_loaded_then_draws_last_known_lists_while_reads_hang(
    authed_page: Page, base_url: str
) -> None:
    page = authed_page
    fake_clock.install(page)
    # Stubs the gh-refresh POST so nothing reaches the real server's gh.
    _mock_board(page)
    held: list = []
    answer = {"hang": True}

    def board_route(route) -> None:
        if answer["hang"]:
            held.append(route)
        else:
            route.fulfill(status=200, content_type="application/json",
                          body=_json.dumps(_board_payload()))

    page.route(re.compile(r".*/api/board(?:\?.*)?$"), board_route)
    page.add_init_script("localStorage.setItem('app-launcher.tab', 'board');")
    page.add_init_script(_SPY_FIRST_BOARD_READ)
    try:
        # Nothing cached and the Board read hangs: the lanes' placeholder
        # counts never show as zeros, and past the budget it says so.
        page.goto(f"{base_url}/", wait_until="domcontentloaded")
        state = page.locator("#boardFetchState")
        expect(state).to_have_attribute("data-state", "loading")
        expect(page.locator("#boardColumns")).to_be_hidden()
        expect(page.locator(".board-count:visible")).to_have_count(0)
        fake_clock.advance(page, 20_000)
        expect(state).to_have_attribute("data-state", "error")
        expect(state.locator(".empty-state-message")).to_have_text("Could not load the Board.")
        expect(page.locator("#boardColumns")).to_be_hidden()

        # A good read after the failure restores the real lanes (and saves
        # the snapshot the reload below paints from).
        answer["hang"] = False
        state.locator(".async-retry").click()
        expect(state).to_be_hidden()
        expect(page.locator("#boardColumns")).to_contain_text("chunk merge fix")

        # Every read hangs on reload: both lists come from their snapshots.
        _seed_now(page, "sessions", {"sessions": [_SNAPSHOT_SESSION]})
        page.route(_HUNG, lambda route: held.append(route))
        count_before = len(held)
        page.reload(wait_until="domcontentloaded")
        expect(page.locator("#boardColumns")).to_be_visible()
        expect(page.locator("#boardColumns")).to_contain_text("chunk merge fix")
        expect(state).to_be_hidden()
        expect(page.locator('#sessionsList [data-session-id="s-snapshot"]')).to_contain_text(
            "Last known session")
        # The live Board read went out at boot, not on the first poll tick.
        page.wait_for_function("() => window.__firstBoardReadByPoll !== null")
        assert page.evaluate("() => window.__firstBoardReadByPoll") is False
        assert len(held) > count_before, "the hung reads never went out"
    finally:
        for route in held:
            try:
                route.abort()
            except Exception:  # noqa: BLE001 - the page may already be gone
                pass

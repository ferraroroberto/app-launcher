"""The Code tab's quieter Sessions list and header (issue #1434, step 2/7 of #1432).

The Code rows speak the Board's status vocabulary without polling the Board:
``/api/claude-code/sessions`` carries each session's Board column and status
(``board_column``, ``board_status``), and a session the Board files under
Your turn shows an attention "needs you" chip, a stalled one a danger
"stalled" chip. An unknown placement (``null``) shows no chip: unknown is
never turned into "needs you". The page header follows the header rule:
only the exceptions, each in its tone, else the plain session count, and
never the running-apps or git counts.

Hermetic: the session list is route-mocked before ``goto()`` (#510), with
fictional sessions.
"""

from __future__ import annotations

import json as _json
import re

import pytest
from playwright.sync_api import Page, expect

from tests.e2e.board.test_board_nav_badge import _session
from tests.e2e.fixtures.waits import stable_eval, wait_until

pytestmark = pytest.mark.smoke


_CHIEF = _session("s-chief", "claude_turn", "awaiting-input", label="chief",
                  name="chief", manual_title="chief")
_WAITING = _session("s-wait", "your_turn", "awaiting-decision")
_STALLED = _session("s-stall", "your_turn", "stalled")
_WORKING = _session("s-work", "claude_turn", "working")
_UNKNOWN = _session("s-unknown", None, None)


def _mock(page: Page, sessions: list[dict]) -> None:
    """Route-mock the list; the sessions route reads ``sessions`` per request,
    so a test swaps its contents and reloads to show another list."""
    def json_route(pattern: str, body: dict) -> None:
        page.route(re.compile(pattern), lambda route: route.fulfill(
            status=200, content_type="application/json", body=_json.dumps(body)))
    json_route(r".*/api/claude-code/sessions$", {"sessions": sessions})
    json_route(r".*/api/claude-code/git-status$", {"projects": []})
    json_route(r".*/api/rate-limits$", {"quota_lines": []})


def _row(page: Page, sid: str):
    return page.locator(f'#sessionsList li[data-session-id="{sid}"]')


def _assert_loading_and_failed_before_none(page: Page, base_url: str) -> None:
    """A held read and a failed one are not "no sessions" (#3544)."""
    _mock(page, [])
    held: list = []
    answer = {"status": 500, "body": "boom"}

    def read(route) -> None:
        # The first read is held; every later one gets the current answer.
        if not held:
            held.append(route)
        else:
            route.fulfill(content_type="application/json", **answer)

    page.route(re.compile(r".*/api/claude-code/sessions$"), read)
    page.goto(f"{base_url}/", wait_until="domcontentloaded")

    state = page.locator("#sessionsState")
    empty = page.locator("#sessionsEmpty")
    wait_until(page, lambda: held, "the first session read")
    expect(state).to_have_text("Reading sessions…")
    expect(empty).to_be_hidden()
    head = page.locator("#homeHeadStatus")
    expect(head).to_have_text("")

    held[0].fulfill(**answer)
    expect(state).to_contain_text("Could not load the sessions.")
    expect(empty).to_be_hidden()
    expect(head).to_have_text("")

    answer.update(status=200, body=_json.dumps({"sessions": []}))
    state.get_by_role("button", name="Retry").click()
    expect(empty).to_be_visible()
    expect(state).to_be_hidden()
    expect(head).to_have_text("0 sessions")



def test_rows_carry_the_boards_chips_and_the_header_falls_back_to_the_plain_count(
    authed_page: Page, base_url: str
) -> None:
    _assert_loading_and_failed_before_none(authed_page, base_url)

    sessions = [_CHIEF, _WAITING, _STALLED, _WORKING, _UNKNOWN]
    _mock(authed_page, sessions)
    authed_page.goto(f"{base_url}/", wait_until="domcontentloaded")

    waiting = _row(authed_page, "s-wait").locator(".session-attention")
    expect(waiting).to_have_text("needs you")
    expect(waiting).to_have_attribute("data-tone", "attention")
    stalled = _row(authed_page, "s-stall").locator(".session-attention")
    expect(stalled).to_have_text("stalled")
    expect(stalled).to_have_attribute("data-tone", "danger")

    # A normal state gets no chip, and neither does an unknown one.
    for sid in ("s-chief", "s-work", "s-unknown"):
        expect(_row(authed_page, sid).locator(".session-attention")).to_have_count(0)

    # The header names the exceptions in their tones, nothing else.
    head = authed_page.locator("#homeHeadStatus")
    expect(head).to_have_text("1 stalled · 1 needs you")
    parts = head.locator(".head-exception")
    expect(parts).to_have_count(2)
    expect(parts.nth(0)).to_have_attribute("data-tone", "danger")
    expect(parts.nth(1)).to_have_attribute("data-tone", "attention")

    # Nothing waits on the user (one row's placement unknown): the plain
    # count, with no running-apps or git part (#1434).
    sessions[:] = [_CHIEF, _WORKING, _UNKNOWN]
    authed_page.reload(wait_until="domcontentloaded")
    expect(head).to_have_text("3 sessions")
    expect(head.locator(".head-exception")).to_have_count(0)
    expect(head).not_to_contain_text("running")
    expect(head).not_to_contain_text("dirty")


@pytest.mark.iphone
def test_header_exceptions_and_a_stopped_chief_row_fit_at_390px(
    authed_page: Page, base_url: str
) -> None:
    """The header rule's two parts fit the phone's header line uncut, in their
    compact form beside the CPU reading, which never hides. With no chief
    running, its row's title and meta stay uncut beside the Start verb
    (#1434)."""
    authed_page.set_viewport_size({"width": 390, "height": 844})
    sessions = [_CHIEF, _WAITING, _STALLED]
    _mock(authed_page, sessions)
    authed_page.goto(f"{base_url}/", wait_until="domcontentloaded")
    head = authed_page.locator("#homeHeadStatus")
    expect(head).to_have_text("1 stalled · 1 you")
    widths = stable_eval(
        head, "el => el.isConnected && el.clientWidth ? [el.clientWidth, el.scrollWidth] : null"
    )
    assert widths[1] <= widths[0], f"the header line is cut at 390px: {widths}"

    sessions[:] = [_WORKING]
    authed_page.reload(wait_until="domcontentloaded")
    row = authed_page.locator("#sessionsList .chief-stopped-row")
    expect(row.locator(".action-row-title")).to_have_text("Chief")
    expect(row.locator(".srow-meta-text")).to_have_text("stopped")
    cut = stable_eval(row, """el => {
      if (!el.isConnected) return null;
      const parts = [el.querySelector('.action-row-title'), el.querySelector('.srow-meta-text')];
      if (parts.some(p => !p || !p.clientWidth)) return null;
      return parts.filter(p => p.scrollWidth > p.clientWidth).map(p => p.textContent);
    }""")
    assert cut == [], f"the stopped chief row cuts {cut} at 390px"

    # The Projects launch toolbar on the same page: one font size across the
    # picker, the switch labels and both buttons; Sync all a bare
    # glyph at the 44px floor; a long name ends in an ellipsis in the combo
    # instead of pushing the buttons onto a row of their own.
    authed_page.locator("details.projects-card").evaluate("el => { el.open = true; }")
    trigger = authed_page.locator("#codingLaunchToolbar .model-combo-trigger")
    refresh = authed_page.locator("#gitRefreshBtn")
    sync = authed_page.locator("#gitSyncAllBtn")
    expect(sync).to_be_visible()
    look = """el => {
      const s = getComputedStyle(el), r = el.getBoundingClientRect();
      return { size: s.fontSize, bg: s.backgroundColor, border: s.borderTopColor,
               radius: s.borderTopLeftRadius, h: r.height, w: r.width, y: r.y };
    }"""
    for theme in ("light", "dark"):
        authed_page.emulate_media(color_scheme=theme)
        authed_page.evaluate("t => { document.documentElement.dataset.theme = t; }", theme)
        sizes = {
            name: loc.evaluate(look)["size"] for name, loc in (
                ("picker", trigger),
                ("switch", authed_page.locator("#codingLaunchToolbar .launch-switch-label").first),
                ("refresh", refresh))
        }
        assert len(set(sizes.values())) == 1, f"{theme}: the toolbar mixes sizes {sizes}"
        r, s = refresh.evaluate(look), sync.evaluate(look)
        # Sync all is an icon button: no fill at rest, at its real 44px box.
        assert s["bg"] == "rgba(0, 0, 0, 0)" and r["bg"] != s["bg"], f"{theme}: Sync all is painted: {s}"
        assert s["w"] >= 44 and s["h"] >= 44, f"{theme}: Sync all's target is {s}"

    trigger.evaluate("el => { el.textContent = 'An exceedingly long preset name that cannot fit one phone row'; }")
    state = trigger.evaluate("""el => ({ overflow: getComputedStyle(el).textOverflow,
      clipped: el.scrollWidth > el.clientWidth })""")
    assert state == {"overflow": "ellipsis", "clipped": True}, state
    # Centres, not tops: the 44px icon button stands taller than the surfaces beside it.
    mid = [m["y"] + m["h"] / 2 for m in (sync.evaluate(look), trigger.evaluate(look))]
    assert abs(mid[0] - mid[1]) <= 0.5, "the buttons wrapped off the model row"

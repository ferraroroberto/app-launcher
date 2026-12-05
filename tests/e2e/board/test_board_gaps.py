"""Board tab e2e: one gap between every pair of adjacent cards, the Code tab's."""

from __future__ import annotations

import re

import pytest
from playwright.sync_api import Page, expect

from tests.e2e.board._journal_support import serve_journal
from tests.e2e.board._support import _board_payload, _mock_board, _open_board, _plan
from tests.e2e.fixtures.waits import stable_eval, wait_until

pytestmark = pytest.mark.smoke

# The gap above each card (to the nearest card over it in its column) and left
# of it (to the nearest card beside it), for the cards `selector` matches. A
# card under a shorter neighbour measures to its own column, so a wrapped lane
# left hanging below the tallest column shows as a wider gap.
_GAPS_JS = """pane => {
  const cards = [...pane.querySelectorAll('__SELECTOR__')]
    .map(el => {
      const r = el.getBoundingClientRect();
      return {name: el.id || el.dataset.surface || el.className, el,
              x: r.x, y: r.y, r: r.right, b: r.bottom, w: r.width, h: r.height};
    })
    .filter(c => c.w > 0 && c.h > 0);
  const over = (a0, a1, b0, b1) => Math.min(a1, b1) - Math.max(a0, b0) > 1;
  const gaps = [];
  for (const c of cards) {
    const above = cards.filter(o => o !== c && o.b <= c.y + 0.5 && over(o.x, o.r, c.x, c.r));
    if (above.length) {
      const near = above.reduce((a, o) => (o.b > a.b ? o : a));
      gaps.push([near.name + ' / ' + c.name, c.y - near.b]);
    }
    const left = cards.filter(o => o !== c && o.r <= c.x + 0.5 && over(o.y, o.b, c.y, c.b));
    if (left.length) {
      const near = left.reduce((a, o) => (o.r > a.r ? o : a));
      gaps.push([near.name + ' | ' + c.name, c.x - near.r]);
    }
  }
  return {names: cards.map(c => c.name), gaps};
}"""

_BOARD_CARDS = (
    ".page-head, .board-toolbar, .board-status, #boardDigest, #boardColumns details.card"
)
_CODE_CARDS = ".pane > .card, .pane > details.card"
# Sub-pixel layout only: a 12px gap reads 11.5 to 12.5.
_TOLERANCE = 0.75


def _measure(page: Page, pane: str, selector: str) -> dict:
    return stable_eval(page.locator(pane), _GAPS_JS.replace("__SELECTOR__", selector))


def _off(label: str, measured: dict, want: float) -> list:
    return [f"{label}: {pair} is {gap:.1f}px, want {want:.1f}"
            for pair, gap in measured["gaps"] if abs(gap - want) > _TOLERANCE]


def _entry(number: int) -> dict:
    return {"kind": "issue", "repo": "demo-repo", "number": number,
            "title": f"A made-up queued item {number}",
            "url": f"https://example.invalid/{number}",
            "updated_at": "2026-07-01T10:00:00Z", "labels": ["enhancement"]}


def _mock_full_board(page: Page, tmp_path) -> None:
    """Every Board card showing, in columns of unequal height."""
    payload = _board_payload()
    payload["columns"]["backlog"] = [_entry(n) for n in range(1, 13)]
    payload["sessions_state"] = {"available": True, "stale": True,
                                 "updated_at": "2026-07-02T11:00:00Z"}
    payload["digest"] = {
        "show": True, "morning": "2026-07-02",
        "journal": {"state": "ok", "reason": "", "merged": [
            {"ts": "2026-07-02T01:00:00Z", "ref": "demo-repo#12", "text": "made-up change",
             "ref_url": "https://example.invalid/12"}], "failed": []},
    }
    _mock_board(page, payload, _plan(tmp_path))
    serve_journal(page)
    page.route(re.compile(r".*/api/inspiration/ideas$"), lambda route: route.fulfill(json={
        "state": "ok", "reason": "", "digest": "2026-07-01", "ledger": [], "sources": None,
        "ideas": [{"id": "i-one", "title": "A made-up idea", "link": "https://example.invalid/i",
                   "source": {"name": "Demo feed", "kind": "x"}, "author": "@demo",
                   "published": "2026-07-01T10:00:00Z", "excerpt": "", "digest": "2026-07-01",
                   "score": 9, "model": "demo", "why_fits": "", "experiment": "",
                   "suggested_repo": "demo-repo", "prompt": "made up"}],
    }))
    page.route(re.compile(r".*/api/board/worktrees(?:\?.*)?$"), lambda route: route.fulfill(json={
        "state": "ok", "reason": "", "kept": 0, "items": [{
            "id": "aaa", "name": "demo-repo-wt-1", "repo": "demo-repo", "number": 1,
            "state": "has-work", "why": "", "branch": "feat/1", "files": 1, "unpushed": 1,
            "ahead": 1, "last_touched": "2026-07-01T10:00:00+00:00", "mark": "m", "issue": "open",
            "closed_at": None, "can_view": True, "can_remove": True}],
    }))


@pytest.mark.iphone
def test_every_board_card_gap_is_the_code_tabs(
    authed_page: Page, base_url: str, browser_name: str, tmp_path
) -> None:
    """#2927 — one gap between adjacent Board cards, across and down, the one
    the Code tab keeps between its cards; the toolbar row sits on it too."""
    page = authed_page
    _mock_full_board(page, tmp_path)
    # The WebKit projection is the iPhone: its own viewport, lanes stacked.
    widths = (1024, 1440, 1800) if browser_name == "chromium" else (None,)
    for width in widths:
        if width:
            page.set_viewport_size({"width": width, "height": 900})
        _open_board(page, base_url)
        for card in ("#boardDigest", "#boardJournal", "#boardIdeas", "#boardWorktrees",
                     "#boardStatus", "#boardColDone"):
            expect(page.locator(card)).to_be_visible()
        page.locator("#tabClaude").click()
        expect(page.locator("#paneClaude .sessions-card")).to_be_visible()
        code = _measure(page, "#paneClaude", ".card.page-head, .card:not(.card .card)")
        reference = [gap for pair, gap in code["gaps"] if " / " in pair]
        assert reference, f"no Code tab gap to compare with: {code}"
        want = reference[-1]
        assert max(reference) - min(reference) <= _TOLERANCE, f"Code tab gaps differ: {code}"

        page.locator("#tabBoard").click()
        expect(page.locator("#boardColumns")).to_be_visible()
        failures = []
        for theme in ("light", "dark"):
            page.evaluate(f"document.documentElement.dataset.theme = '{theme}'")
            board = _measure(page, "#paneBoard", _BOARD_CARDS)
            label = f"{width or 'phone'}px {theme}"
            print(f"{label}: Code {want:.1f}px, Board " + ", ".join(
                f"{pair} {gap:.1f}" for pair, gap in board["gaps"]))
            failures += _off(label, board, want)
        assert not failures, "\n".join(failures)
        # A fold changes a lane's height with no render: the lanes below follow
        # a frame later, once the resize observer has seen it.
        page.locator("#boardJournal > summary").click()
        expect(page.locator("#boardJournal")).not_to_have_attribute("open", "")
        wait_until(page, lambda: not _off("", _measure(page, "#paneBoard", _BOARD_CARDS), want),
                   f"the gaps after folding the journal at {width or 'phone'}px")
        page.locator("#boardJournal > summary").click()

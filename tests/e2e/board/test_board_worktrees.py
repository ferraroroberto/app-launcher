"""The Board's Leftover worktrees card: the rows, their tap, and the menu's Keep and Remove.

Hermetic: the section and every worktree route are made up, so nothing reaches
a real folder. Covered: each row's words, an unknown row shown as unknown, a
tap opening the changes in the read-only overlay, Remove asking again and naming what is lost,
Keep dropping the row, then an unavailable sweep drawn as a dash, never zero.
"""

from __future__ import annotations

import json
import re
from datetime import datetime

import pytest
from playwright.sync_api import Page, expect

from tests.e2e._surface import surface
from tests.e2e.board._chief_support import (
    _board_payload,
    _mock_board,
    _open_board,
)
from tests.e2e.fixtures.ui import open_row_menu

pytestmark = pytest.mark.smoke

# The page writes a date's year only when it is not the current one, so the
# clock is pinned on each side of that rule around the fixture's 2026 dates.
_SAME_YEAR = datetime(2026, 12, 15, 12, 0)
_LATER_YEAR = datetime(2027, 1, 15, 12, 0)


def _item(wid: str, number: int, **extra) -> dict:
    return {
        "id": wid, "name": f"demo-repo-wt-{number}", "repo": "demo-repo", "number": number,
        "state": "has-work", "why": "", "branch": f"feat/{number}", "files": 4, "unpushed": 2,
        "ahead": 2, "last_touched": "2026-11-20T10:00:00+00:00", "mark": "m" + wid, "issue": "closed",
        "closed_at": "2026-11-21T12:00:00Z", "can_view": True, "can_remove": True, **extra,
    }


def _menu(page: Page, row):
    """The open ⋮ menu of one worktree row."""
    row.locator(".board-worktree-kebab").click()
    return open_row_menu(page)


def _open_worktrees(page: Page, base_url: str, now: datetime):
    """The Board's card, expanded, as read on ``now``."""
    page.clock.set_fixed_time(now)
    _open_board(page, base_url)
    card = page.locator("#boardWorktrees")
    expect(card.locator(".board-worktrees-count")).to_have_text("2")
    card.locator("summary").click()
    return card


def _assert_menus_say_why(page: Page, rows) -> None:
    """Why each is still here is the menu's header, so the row keeps one meta line."""
    expect(_menu(page, rows.nth(1))).to_contain_text("PR state not established")
    page.keyboard.press("Escape")
    expect(_menu(page, rows.first)).to_contain_text("Issue closed 21 Nov 2026, nothing pushed")
    surface(page, "board.worktree-menu")
    page.keyboard.press("Escape")


def _assert_removal_locks_then_reports(page: Page, row, served: dict) -> None:
    """While the job runs the row says so and its actions are locked; then the helper's reason shows."""
    expect(row.locator(".board-worktree-removing")).to_have_text("Removing…")
    for name in ("See changes", "Remove"):
        expect(_menu(page, row).get_by_role("menuitem", name=name)).to_have_attribute("aria-disabled", "true")
        page.keyboard.press("Escape")
    served["removals"] = {"bbb": {"outcome": "kept", "message": "Kept: 1 commit not merged anywhere"}}
    expect(row.locator(".board-worktree-outcome")).to_have_text("Kept: 1 commit not merged anywhere", timeout=8000)
    expect(_menu(page, row).get_by_role("menuitem", name="Remove")).not_to_have_attribute("aria-disabled", "true")
    page.keyboard.press("Escape")


def test_leftover_worktrees_are_read_kept_and_removed_only_after_asking(
    authed_page: Page, base_url: str,
) -> None:
    page = authed_page
    first = _item("aaa", 12)
    second = _item("bbb", 13, state="unknown", why="PR state not established", files=None, mark=None,
                   issue="open", closed_at=None)
    served = {"state": "ok", "reason": "", "items": [first, second], "kept": 0}
    posts: list = []

    def decide(route) -> None:
        posts.append((route.request.url.rsplit("/", 1)[-1], json.loads(route.request.post_data)))
        served.update(items=[second], kept=1)
        route.fulfill(json=served)

    removals: list = []

    def start_removal(route) -> None:
        removals.append(route.request.url.rsplit("/", 2)[-2])
        served["removals"] = {"bbb": {"outcome": "removing", "message": "Removing…"}}
        route.fulfill(json=served)

    _mock_board(page, _board_payload(with_chief=False))
    page.route(re.compile(r".*/api/board/worktrees(?:\?.*)?$"), lambda route: route.fulfill(json=served))
    page.route(re.compile(r".*/api/board/worktrees/aaa/(keep|remove)$"), decide)
    page.route(re.compile(r".*/api/board/worktrees/aaa/changes$"), lambda route: route.fulfill(json={
        "id": "aaa", "name": "demo-repo-wt-12", "branch": "feat/12", "counts": {"files": 1},
        "files": [{"path": "a.txt", "status": "M", "staged": False}],
    }))
    card = _open_worktrees(page, base_url, _SAME_YEAR)
    rows = card.locator(".board-worktree")
    expect(_menu(page, rows.first)).to_contain_text("Issue closed 21 Nov, nothing pushed")
    page.keyboard.press("Escape")

    card = _open_worktrees(page, base_url, _LATER_YEAR)
    expect(rows.first).to_contain_text("demo-repo, #12")
    expect(rows.first).to_contain_text("4 files changed, 2 unpushed commits")
    expect(rows.nth(1)).to_contain_text("Unknown")
    expect(rows.nth(1)).to_contain_text("Contents unknown")
    surface(page, "board.worktrees")

    _assert_menus_say_why(page, rows)
    rows.first.locator(".action-row-main").click()
    overlay = page.locator("#changesOverlay")
    expect(overlay.locator(".chg-file")).to_have_count(1)
    expect(overlay.locator(".chg-row-kebab")).to_have_count(0)  # nothing to discard here
    overlay.locator("#changesClose").click()

    _menu(page, rows.first).get_by_role("menuitem", name="Remove").click()
    confirm = page.locator("#confirmDialog")
    expect(confirm).to_contain_text("Lost for good: 4 changed files")
    expect(confirm).to_contain_text("2 unpushed commits will then exist only on the local branch feat/12")
    confirm.locator("#confirmDialogClose").click()
    expect(confirm).to_be_hidden()
    assert posts == []

    _menu(page, rows.first).get_by_role("menuitem", name="Keep").click()
    expect(rows).to_have_count(1)
    expect(card.locator(".board-worktrees-line")).to_contain_text("1 kept one is hidden")
    assert posts == [("keep", {"mark": "maaa"})]

    # Remove is a background job: the row says so in place, locks its actions, then shows the helper's reason.
    served.update(removals={})
    page.route(re.compile(r".*/api/board/worktrees/bbb/remove$"), start_removal)
    row = rows.first
    _menu(page, row).get_by_role("menuitem", name="Remove").click()
    page.locator("#confirmDialog").get_by_role("button", name="Remove worktree").click()
    _assert_removal_locks_then_reports(page, row, served)
    assert removals == ["bbb"]

    served.update(state="unavailable", reason="No sweep here.", items=[], kept=0)
    page.locator("#boardRefresh").click()
    expect(card.locator(".board-worktrees-count")).to_have_text("—")
    expect(card.locator(".board-worktrees-line")).to_have_text("Worktrees unavailable. No sweep here.")


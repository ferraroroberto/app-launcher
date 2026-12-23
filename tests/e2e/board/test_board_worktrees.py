"""The Board's Leftover worktrees card: the rows, See changes, Keep and Remove.

Hermetic: the section and every worktree route are made up, so nothing reaches
a real folder. Covered: each row's words, an unknown row shown as unknown, See
changes in the read-only overlay, Remove asking again and naming what is lost,
Keep dropping the row, then an unavailable sweep drawn as a dash, never zero.
"""

from __future__ import annotations

import json
import re

import pytest
from playwright.sync_api import Page, expect

from tests.e2e._surface import surface
from tests.e2e.board._chief_support import (
    _board_payload,
    _mock_board,
    _open_board,
)

pytestmark = pytest.mark.smoke


def _item(wid: str, number: int, **extra) -> dict:
    return {
        "id": wid, "name": f"demo-repo-wt-{number}", "repo": "demo-repo", "number": number,
        "state": "has-work", "why": "", "branch": f"feat/{number}", "files": 4, "unpushed": 2,
        "ahead": 2, "last_touched": "2026-11-20T10:00:00+00:00", "mark": "m" + wid, "issue": "closed",
        "closed_at": "2026-11-21T12:00:00Z", "can_view": True, "can_remove": True, **extra,
    }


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
    _open_board(page, base_url)

    card = page.locator("#boardWorktrees")
    expect(card.locator(".board-worktrees-count")).to_have_text("2")
    card.locator("summary").click()
    rows = card.locator(".board-worktree")
    expect(rows.first).to_contain_text("demo-repo, #12")
    expect(rows.first).to_contain_text("4 files changed, 2 unpushed commits")
    expect(rows.first).to_contain_text("Issue closed 21 Nov, nothing pushed")
    expect(rows.nth(1)).to_contain_text("Unknown")
    expect(rows.nth(1)).to_contain_text("Contents unknown")
    expect(rows.nth(1)).to_contain_text("PR state not established")
    surface(page, "board.worktrees")

    rows.first.get_by_role("button", name="See changes").click()
    overlay = page.locator("#changesOverlay")
    expect(overlay.locator(".chg-file")).to_have_count(1)
    expect(overlay.locator(".chg-row-kebab")).to_have_count(0)  # nothing to discard here
    overlay.locator("#changesClose").click()

    rows.first.get_by_role("button", name="Remove").click()
    confirm = page.locator("#confirmDialog")
    expect(confirm).to_contain_text("Lost for good: 4 changed files")
    expect(confirm).to_contain_text("2 unpushed commits will then exist only on the local branch feat/12")
    confirm.locator("#confirmDialogClose").click()
    expect(confirm).to_be_hidden()
    assert posts == []

    rows.first.get_by_role("button", name="Keep").click()
    expect(rows).to_have_count(1)
    expect(card.locator(".board-worktrees-line")).to_contain_text("1 kept one is hidden")
    assert posts == [("keep", {"mark": "maaa"})]

    # Remove is a background job: the row says so in place, locks its buttons, then shows the helper's reason.
    served.update(removals={})
    page.route(re.compile(r".*/api/board/worktrees/bbb/remove$"), start_removal)
    row = rows.first
    row.get_by_role("button", name="Remove").click()
    page.locator("#confirmDialog").get_by_role("button", name="Remove worktree").click()
    expect(row.locator(".board-worktree-removing")).to_have_text("Removing…")
    for name in ("See changes", "Removing…"):
        expect(row.get_by_role("button", name=name)).to_be_disabled()
    assert removals == ["bbb"]
    served["removals"] = {"bbb": {"outcome": "kept", "message": "Kept: 1 commit not merged anywhere"}}
    expect(row.locator(".board-worktree-outcome")).to_have_text("Kept: 1 commit not merged anywhere", timeout=8000)
    expect(row.get_by_role("button", name="Remove")).to_be_enabled()

    served.update(state="unavailable", reason="No sweep here.", items=[], kept=0)
    page.locator("#boardRefresh").click()
    expect(card.locator(".board-worktrees-count")).to_have_text("—")
    expect(card.locator(".board-worktrees-line")).to_have_text("Worktrees unavailable. No sweep here.")


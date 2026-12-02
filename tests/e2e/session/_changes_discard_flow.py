"""Show changes' discard, driven inside the overlay test (budget: no node of its own).

A project file row's ⋮ offers Discard changes (tracked) or Delete file
(untracked); the bar's ⋮ offers the Discard all choices. Every discard opens
the confirm sheet first, which names the files and any live session in the
folder; the POST carries exactly the files the sheet named. After it the
panel and the tiles' git state are read again; a refused POST leaves the
panel as it was. Every route is installed before ``goto()`` (#510).
"""

from __future__ import annotations

import json
import re

from playwright.sync_api import Page, expect

from tests.e2e._surface import surface
from tests.e2e.fixtures.ui import open_row_menu
from tests.e2e.fixtures.waits import flush_requests, wait_until

_LIVE = {
    "session_id": "s-live", "kind": "pty", "agent": "claude", "label": "", "project_dir": "C:\\sample\\alpha",
    "name": "alpha", "flags": "", "started_at": 0, "alive": True, "rows": 40, "cols": 120,
    "live_title": "", "prompt_title": "", "manual_title": "Fix the parser", "output_chars": 10,
    "board_column": "claude_turn", "board_status": "working",
}


def install(page: Page, fetched: dict) -> None:
    """Routes for the discard POST, a fresh git-status read and a live session
    in alpha's folder. The first POST is refused, the rest succeed."""
    fetched.update(discard=[], fresh=0)

    def _discard(route):
        paths = json.loads(route.request.post_data or "{}").get("paths")
        fetched["discard"].append(paths)
        if len(fetched["discard"]) == 1:
            route.fulfill(status=400, content_type="application/json",
                          body=json.dumps({"detail": "bad path: path escapes the project"}))
            return
        route.fulfill(status=200, content_type="application/json", body=json.dumps(
            {"ok": True, "restored": [p for p in paths if p != "notes/todo.md"],
             "recycled": [p for p in paths if p == "notes/todo.md"], "skipped": [], "failed": []}))

    def _fresh(route):
        fetched["fresh"] += 1
        route.fallback()

    page.route(re.compile(r".*/api/claude-code/changes/alpha/discard$"), _discard)
    page.route(re.compile(r".*/api/claude-code/git-status\?fresh=true$"), _fresh)
    page.route(re.compile(r".*/api/claude-code/sessions$"), lambda route: route.fulfill(
        status=200, content_type="application/json", body=json.dumps({"sessions": [_LIVE]})))


def run(page: Page, fetched: dict, files: list) -> None:
    """With alpha's panel open on ``files``: cancel, a refused discard, then Discard all."""
    rows = page.locator("#changesList .chg-file")
    sheet = page.locator("#confirmDialog")
    message = page.locator("#confirmDialogMessage")

    # The row ⋮ opens its menu without folding the row; ✕ on the sheet sends nothing.
    rows.last.locator(".chg-row-kebab").click()
    surface(page, "code.changes-row-menu")
    expect(rows.last).not_to_have_attribute("open", "")
    open_row_menu(page).locator("[data-item=chg-discard]", has_text="Delete file").click()
    expect(page.locator("#confirmDialogTitle")).to_have_text("Delete todo.md?")
    expect(message).to_contain_text("Recycle Bin")
    page.locator("#confirmDialogClose").click()
    expect(sheet).to_be_hidden()
    expect(page.locator("#changesOverlay")).to_be_visible()
    rows.first.locator(".chg-row-kebab").click()
    expect(open_row_menu(page).locator("[data-item=chg-discard]")).to_have_text("Discard changes")
    page.keyboard.press("Escape")
    # The menu is gone before the next one opens: a click while it was still
    # closing could land on the old menu's teardown under load (WebKit).
    expect(open_row_menu(page)).to_have_count(0)
    expect(page.locator("#changesOverlay")).to_be_visible()
    assert fetched["discard"] == []

    # A refused discard says so and leaves the panel as it was.
    reads = len(fetched["changes"])
    page.locator("#changesMore").click()
    surface(page, "code.changes-discard-all-menu")
    open_row_menu(page).locator("[data-item=chg-discard-tracked]").click()
    expect(page.locator("#confirmDialogTitle")).to_have_text("Discard 2 tracked changes?")
    page.locator("#confirmDialogOk").click()
    expect(page.locator(".toast", has_text="Couldn’t discard")).to_be_visible()
    flush_requests(page)
    assert fetched["discard"] == [[f["path"] for f in files if f["status"] != "U"]]
    assert len(fetched["changes"]) == reads
    expect(rows).to_have_count(len(files))

    # Discard all names every file and the live session, sends exactly those,
    # then the panel and the tiles' git state are read again.
    page.locator("#changesMore").click()
    open_row_menu(page).locator("[data-item=chg-discard-all]").click()
    expect(page.locator("#confirmDialogTitle")).to_have_text(f"Discard all {len(files)} files?")
    expect(message).to_contain_text("A live session works in this folder: Fix the parser")
    for f in files:
        expect(message).to_contain_text(f["path"])
    page.locator("#confirmDialogOk").click()
    wait_until(page, lambda: len(fetched["discard"]) == 2, "the Discard all POST")
    assert fetched["discard"][1] == [f["path"] for f in files]
    wait_until(page, lambda: len(fetched["changes"]) == reads + 1, "the panel to re-read")
    wait_until(page, lambda: fetched["fresh"] > 0, "a fresh git-status read")

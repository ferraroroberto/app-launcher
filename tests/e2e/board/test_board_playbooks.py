"""The Board's Playbooks: save a lane's brief from a Done row, list, rename, delete, start with one.

Hermetic: /api/board and the playbook routes are mocked with made-up data, so
nothing reaches the owner's real briefs or starts a real lane.
"""

from __future__ import annotations

import re

import pytest
from playwright.sync_api import Page, expect

from tests.e2e._surface import surface
from tests.e2e.board._support import _board_payload, _mock_board, _open_board, _unfold
from tests.e2e.fixtures.ui import open_row_menu
from tests.e2e.fixtures.waits import wait_until

pytestmark = pytest.mark.smoke

_DONE = {
    "kind": "issue", "repo": "demo-project", "number": 21, "title": "made-up merged change",
    "url": "u21", "updated_at": "2026-07-02T08:00:00Z", "closed_at": "2026-07-02T08:00:00Z",
    "state": "closed", "labels": [],
}
_BACKLOG = {
    "kind": "issue", "repo": "demo-project", "number": 30, "title": "made-up queued change",
    "url": "u30", "updated_at": "2026-07-01T10:00:00Z", "labels": ["enhancement"],
}


def _playbook(**extra) -> dict:
    return {"id": "pb1", "name": "Docs sweep", "source": "demo-project#21", "saved_at": 1.0,
            "last_used": None, "chars": 20, **extra}


def test_a_lane_brief_is_saved_listed_renamed_started_from_and_deleted(
    authed_page: Page, base_url: str
) -> None:
    page = authed_page
    served = {"body": {"playbooks": [], "lane_briefs": ["demo-project#21"]}}
    sent: list = []
    payload = _board_payload()
    payload["columns"]["done"] = [_DONE]
    payload["columns"]["backlog"] = [_BACKLOG]
    page.route(re.compile(r".*/api/apps$"), lambda route: route.fulfill(json={"scan_root": "", "apps": [{
        "id": "cc-demo", "kind": "claude-code", "name": "demo-project", "project_dir": "E:/demo-project"}]}))
    _mock_board(page, payload)
    page.route(re.compile(r".*/api/board/playbooks$"), lambda route: route.fulfill(json=served["body"]))

    def one(route) -> None:
        method = route.request.method
        if method == "GET":
            route.fulfill(json={**_playbook(), "text": "scope: docs only"})
        elif method == "PATCH":
            sent.append(("PATCH", route.request.post_data_json))
            served["body"] = {"playbooks": [_playbook(name="Docs pass")], "lane_briefs": []}
            route.fulfill(json=_playbook(name="Docs pass"))
        else:
            sent.append(("DELETE", None))
            served["body"] = {"playbooks": [], "lane_briefs": []}
            route.fulfill(json={"deleted": True, "id": "pb1"})

    page.route(re.compile(r".*/api/board/playbooks/pb1$"), one)

    def save(route) -> None:
        sent.append(("SAVE", route.request.post_data_json))
        served["body"] = {"playbooks": [_playbook()], "lane_briefs": ["demo-project#21"]}
        route.fulfill(json=_playbook())

    page.route(re.compile(r".*/api/board/playbooks/save$"), save)
    page.route(re.compile(r".*/api/board/issues/start$"), lambda route: (
        sent.append(("START", route.request.post_data_json)),
        route.fulfill(json={"launched": "/issue-start 30 --brief x", "repo": "demo-project",
                            "session": {"session_id": "sZ", "kind": "remote", "name": "demo-project"}}),
    ))
    _open_board(page, base_url)
    _unfold(page, "boardColDone", "boardColBacklog")

    # No playbook yet: the card is hidden and the backlog menu has no entry for one.
    expect(page.locator("#boardPlaybooks")).to_be_hidden()

    # Save from the Done row: ask for a name, post it with the lane.
    page.locator("#boardColDone .board-done-kebab").click()
    open_row_menu(page).locator("[data-item=board-done-playbook]").click()
    dialog = page.locator("#confirmDialog")
    dialog.locator("#confirmDialogInput").fill("Docs sweep")
    dialog.locator("#confirmDialogOk").click()
    expect(page.locator("#boardPlaybooks .board-playbook .action-row-title")).to_have_text("Docs sweep", timeout=15_000)
    assert sent[0] == ("SAVE", {"repo": "demo-project", "number": 21, "name": "Docs sweep"})
    expect(page.locator("#boardPlaybooks .board-playbook")).to_contain_text("from demo-project#21 · never used")
    surface(page, "board.playbooks")
    # The row's lane is now a playbook: nothing is left to offer, so its kebab is gone.
    expect(page.locator("#boardColDone .board-done-kebab")).to_have_count(0)

    # Start a backlog issue from the playbook: the brief is pre-filled, edited, sent with the id.
    page.locator('#boardColBacklog .board-issue-kebab').click()
    open_row_menu(page).locator("[data-item=board-issue-playbook]").click()
    sheet = page.locator("#playbookStartDialog")
    expect(sheet.locator("#playbookStartText")).to_have_value("scope: docs only")
    sheet.locator("#playbookStartText").fill("scope: docs only, plus #30")
    sheet.locator("#playbookStartGo").click()
    expect(sheet).to_be_hidden()


    wait_until(page, lambda: any(kind == "START" for kind, _ in sent), "the start request")
    start = next(body for kind, body in sent if kind == "START")
    assert start["playbook"] == "pb1" and start["brief"] == "scope: docs only, plus #30", start
    assert start["number"] == 30 and start["mode"] == "start"

    # Rename and delete from the row's menu.
    page.locator("#boardPlaybooks .board-playbook-kebab").click()
    surface(page, "board.playbook-menu")
    open_row_menu(page).locator("[data-item=board-playbook-rename]").click()
    page.locator("#confirmDialogInput").fill("Docs pass")
    page.locator("#confirmDialogOk").click()
    expect(page.locator("#boardPlaybooks .board-playbook .action-row-title")).to_have_text("Docs pass", timeout=15_000)
    assert ("PATCH", {"name": "Docs pass"}) in sent

    page.locator("#boardPlaybooks .board-playbook-kebab").click()
    open_row_menu(page).locator("[data-item=board-playbook-delete]").click()
    page.locator("#confirmDialogOk").click()
    expect(page.locator("#boardPlaybooks")).to_be_hidden(timeout=15_000)
    assert ("DELETE", None) in sent

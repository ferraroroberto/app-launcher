"""A chief lane's two ⋮ menus, on a phone and on a desktop.

On a 390 x 844 phone both open whole, with no scrolling: what the row's swipe,
the session view or a desktop does better is left out, and Show repo diff and
Summarize & read move behind Changed files and Read aloud. A desktop keeps every
item. In both, a lane with an issue and a brief offers Issue and Brief, and a
session with neither offers neither.
"""
from __future__ import annotations

import json as _json
import re

import pytest
from playwright.sync_api import Page, expect

from tests.e2e._readaloud_menu import (
    READ_ITEM,
    open_menu,
    stub_hub_health,
    wait_for_hub_probe,
)
from tests.e2e._surface import surface
from tests.e2e.fixtures.ui import open_row_menu, open_session_row, stub_session_mirror
from tests.e2e.fixtures.waits import stable_eval
from tests.e2e.session.test_session_mode_toggle import (
    _mock_git_status,
    _mock_sessions_list,
    _mock_transcript,
    _row,
    _session_row,
)

pytestmark = pytest.mark.smoke

_LANE, _PLAIN = "sid-menu-lane", "sid-menu-plain"
_URL = "https://git.example.com/group/proj/-/issues/7"
_PHONE = {"viewport": {"width": 390, "height": 844}, "has_touch": True, "is_mobile": True}
_LOAD = {"percent": 12, "hot": False, "cores_used": 2, "cores": 16, "memory_mb": 900}
# The row's labels on a phone, and what the same row adds on a desktop.
_ROW_PHONE = ["Terminal", "Chat", "Issue proj#7", "Brief", "Rename", "Restart",
              "Release from chief", "Compact", "Compact and quit", "Quit session"]
_ROW_DESKTOP = ["Terminal", "Chat", "Issue proj#7", "Brief", "Background tasks", "Links", "Processes",
                "Open in new window", "Rename", "Copy path", "Copy link", "Restart",
                "Release from chief", "Compact", "Compact and quit", "Quit session"]
_COMMANDS = ["Interrupt", "Compact", "Compact and quit", "Restart", "Release from chief", "Rename", "Copy link"]
_VIEW_PHONE = [*_COMMANDS, "Issue proj#7", "Brief", "Changed files", "Background tasks", "Links",
               "Processes", "Read aloud", "Hide steps", "Hide automatic", "Quit session"]
_VIEW_DESKTOP = [*_COMMANDS, "Copy path", "Issue proj#7", "Brief", "Download snapshot", "Changed files",
                 "Show repo diff", "Background tasks", "Links", "Processes", "Read aloud",
                 "Summarize & read", "Hide steps", "Hide automatic", "Quit session"]
_OVERFLOW = "el => el.scrollHeight - el.clientHeight"


def _serve(page: Page) -> None:
    lane = _session_row(_LANE, kind="pty", agent="claude", title="Menu lane")
    lane.update(issue="proj#7", issue_url=_URL, has_brief=True, restart=None, chief_lane=True,
                load=_LOAD, board_status="working")
    plain = _session_row(_PLAIN, kind="pty", agent="claude", title="Plain session")
    plain.update(issue=None, issue_url=None, has_brief=False)
    _mock_git_status(page)
    _mock_sessions_list(page, [lane, plain])
    for sid in (_LANE, _PLAIN):
        _mock_transcript(page, sid, [])
    page.route(re.compile(r".*/api/claude-code/sessions/" + _LANE + r"/brief$"), lambda route: route.fulfill(
        status=200, content_type="application/json",
        body=_json.dumps({"issue": "proj#7", "text": "## Scope\n\nOnly the **menus**."})))
    page.route(re.compile(r".*/api/claude-code/sessions/" + _LANE + r"/changed-files.*"), lambda route: route.fulfill(
        status=200, content_type="application/json",
        body=_json.dumps({"available": True, "files": [], "counts": {}, "project_exists": True})))
    page.route(re.compile(r".*/api/claude-code/sessions/" + _LANE + r"/repo-changes$"), lambda route: route.fulfill(
        status=200, content_type="application/json",
        body=_json.dumps({"id": _LANE, "name": "proj", "dir": "<root>", "branch": "main", "files": [],
                          "counts": {"files": 0, "additions": 0, "deletions": 0}})))
    page.add_init_script("window.open = (...args) => { (window.__opened = window.__opened || []).push(args); };")
    stub_hub_health(page)
    stub_session_mirror(page)


def _row_menu(page: Page, sid: str):
    _row(page, sid).locator(".session-kebab").click()
    return open_row_menu(page)


def _open_brief(page: Page, menu) -> None:
    """Brief shows the text rendered, and closing it leaves the page as it was."""
    menu.get_by_role("menuitem", name="Show the brief").click()
    viewer = page.locator("#htmlViewer")
    expect(viewer.locator("#htmlViewerName")).to_have_text("Brief · proj#7")
    expect(viewer.locator("#htmlViewerBody h2")).to_have_text("Scope")
    expect(viewer.locator("#htmlViewerBody strong")).to_have_text("menus")
    page.locator("#htmlViewerClose").click()
    expect(viewer).to_be_hidden()


def _open_issue(page: Page, menu, times: int) -> None:
    menu.get_by_role("menuitem", name="Open issue proj#7").click()
    assert page.evaluate("() => window.__opened") == [[_URL, "_blank", "noopener,noreferrer"]] * times


def _check_both_menus(page: Page, base_url: str, row_labels: list, view_labels: list, fits: bool) -> None:
    _serve(page)
    page.goto(base_url, wait_until="domcontentloaded")
    plain = _row_menu(page, _PLAIN)
    expect(plain.get_by_role("menuitem", name="Rename")).to_be_visible()
    expect(plain.get_by_role("menuitem", name=re.compile("issue|brief", re.I))).to_have_count(0)
    page.keyboard.press("Escape")

    menu = _row_menu(page, _LANE)
    expect(menu.locator(".row-menu-label")).to_have_text(row_labels)
    if fits:
        assert stable_eval(menu, _OVERFLOW) <= 0
    _open_issue(page, menu, 1)
    _open_brief(page, _row_menu(page, _LANE))

    open_session_row(page, _row(page, _LANE), mode="chat")
    wait_for_hub_probe(page)
    open_menu(page)
    menu = page.locator(".terminal-menu")
    expect(menu.locator(".row-menu-label")).to_have_text(view_labels)
    if fits:
        assert stable_eval(menu, _OVERFLOW) <= 0
    _open_issue(page, menu, 2)
    open_menu(page)
    _open_brief(page, menu)


@pytest.mark.iphone
@pytest.mark.browser_context_args(**_PHONE)
def test_on_a_phone_both_menus_fit_and_the_folded_items_are_one_tap_further(
    authed_page: Page, base_url: str
) -> None:
    page = authed_page
    _check_both_menus(page, base_url, _ROW_PHONE, _VIEW_PHONE, fits=True)

    open_menu(page)
    page.locator(".terminal-menu").get_by_role("menuitem", name="Changed files").click()
    page.locator("#changesList").get_by_role("button", name="Show repo diff").click()
    expect(page.locator("#changesTitle")).to_contain_text("Repo diff · Menu lane")
    page.locator("#changesClose").click()

    page.route("**/api/tts/summarize", lambda route: route.fulfill(
        status=200, content_type="application/json", body='{"summary": "Short version."}'))
    open_menu(page)
    page.locator(READ_ITEM).click()
    sheet = page.locator("#readAloudSheet")
    expect(sheet.get_by_role("button", name="Read the last reply")).to_be_visible()
    surface(page, "readback.read-aloud-sheet")
    sheet.get_by_role("button", name="Summarize & read").click()
    expect(sheet).to_be_hidden()
    expect(page.locator("#summaryModalText")).to_have_text("Short version.")


def test_on_a_desktop_both_menus_keep_every_item(authed_page: Page, base_url: str) -> None:
    _check_both_menus(authed_page, base_url, _ROW_DESKTOP, _VIEW_DESKTOP, fits=False)

"""Hand to chief and Release from chief, from both session menus.

Hermetic: the sessions list and the chief-lane route are mocked, and the list
answers from what the route was told, as the server does. The server's side is
``tests/unit/chief/test_lane_handover.py``.
"""

from __future__ import annotations

import json as _json
import re

import pytest
from playwright.sync_api import Page, expect

from tests.e2e._surface import surface
from tests.e2e.fixtures.ui import open_row_menu
from tests.e2e.fixtures.waits import OVERLAY_OPEN_MS, stable_eval
from tests.e2e.session.test_session_mode_toggle import (
    _mock_git_status,
    _mock_transcript,
    _row,
    _session_row,
)

pytestmark = [pytest.mark.smoke, pytest.mark.iphone]

_SID = "sid-lane-3330"
_CHIEF = "sid-chief-3330"

_FIT = """dialog => {
  const button = dialog.querySelector('#chiefLaneSubmit').getBoundingClientRect();
  const field = dialog.querySelector('#chiefLaneNumber').getBoundingClientRect();
  const card = dialog.querySelector('.detail-card');
  if (!button.height || !field.height) return null;
  return {over: card.scrollWidth - card.clientWidth, button: button.height,
          inside: field.right <= innerWidth && button.right <= innerWidth};
}"""


def _mock(page: Page, posts: list) -> None:
    lane = {"managed": False}
    _mock_git_status(page)
    _mock_transcript(page, _SID, [])

    def sessions(route) -> None:
        rows = [
            {**_session_row(_SID, kind="remote", agent="claude", title="Garden notes"),
             "chief_lane": lane["managed"]},
            {**_session_row(_CHIEF, kind="remote", agent="claude", title="Chief"),
             "label": "chief", "chief_lane": None},
        ]
        route.fulfill(status=200, content_type="application/json", body=_json.dumps({"sessions": rows}))

    def chief_lane(route) -> None:
        body = route.request.post_data_json
        posts.append(body)
        if body["action"] == "hand" and "number" not in body:
            answer = {"done": False, "needs_issue": True, "repo": "demo-garden"}
        else:
            lane["managed"] = body["action"] == "hand"
            answer = {"done": True, "managed": lane["managed"], "repo": "demo-garden", "number": 58,
                      "event": "sent", "chief_live": True}
        route.fulfill(status=200, content_type="application/json", body=_json.dumps(answer))

    page.route(re.compile(r".*/api/claude-code/sessions$"), sessions)
    page.route(re.compile(r".*/api/claude-code/sessions/" + _SID + r"/chief-lane$"), chief_lane)


def test_a_session_is_handed_to_the_chief_and_released(authed_page: Page, base_url: str) -> None:
    posts: list = []
    _mock(authed_page, posts)
    authed_page.goto(base_url, wait_until="domcontentloaded")
    row = _row(authed_page, _SID)
    lane_chip = row.locator(".session-chief-lane")
    hand = re.compile(r"^Hand session to the chief$")
    release = re.compile(r"^Release session from the chief$")

    # The chief's own row offers neither.
    _row(authed_page, _CHIEF).locator(".session-kebab").click()
    menu = open_row_menu(authed_page)
    expect(menu.locator("[data-item=action-stop-close]")).to_have_count(1)
    expect(menu.get_by_role("menuitem", name=hand)).to_have_count(0)
    expect(menu.get_by_role("menuitem", name=release)).to_have_count(0)
    authed_page.keyboard.press("Escape")

    # Unmanaged: Hand only. No issue can be read, so the dialog asks for it.
    expect(lane_chip).to_have_count(0)
    row.locator(".session-kebab").click()
    menu = open_row_menu(authed_page)
    expect(menu.get_by_role("menuitem", name=release)).to_have_count(0)
    menu.get_by_role("menuitem", name=hand).click()
    dialog = authed_page.locator("#chiefLaneDialog")
    expect(dialog).to_be_visible()
    expect(dialog.locator("#chiefLaneHelp")).to_contain_text("demo-garden")
    surface(authed_page, "code.hand-to-chief-dialog")
    fit = stable_eval(dialog, _FIT)
    assert fit["over"] <= 0 and fit["inside"] and fit["button"] >= 44, fit
    dialog.locator("#chiefLaneNumber").fill("58")
    dialog.locator("#chiefLaneSubmit").click()
    expect(dialog).to_be_hidden()
    expect(lane_chip).to_have_text("chief")
    assert posts == [{"action": "hand"}, {"action": "hand", "number": 58}]

    # Managed: the open session's own menu offers Release only.
    row.locator(".session-open").click()
    expect(authed_page.locator("#terminalOverlay")).to_be_visible(timeout=OVERLAY_OPEN_MS)
    authed_page.locator("#terminalMenu").click()
    bar_menu = authed_page.locator(".terminal-menu")
    expect(bar_menu.get_by_role("menuitem", name=hand)).to_have_count(0)
    bar_menu.get_by_role("menuitem", name=release).click()
    expect(lane_chip).to_have_count(0)
    assert posts[-1] == {"action": "release"}
    authed_page.locator("#terminalMenu").click()
    expect(bar_menu.get_by_role("menuitem", name=hand)).to_have_count(1)

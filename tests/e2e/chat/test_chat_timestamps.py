"""A chat message says how old it is (issue #3083).

Today's messages show the clock, yesterday's say "Yesterday", older ones show
their date, on the prompt's foot and the agent turn's header alike. A
long-press puts the full date and time in place without folding the turn, and a
view left open past midnight relabels itself on its next live read. The label
rules themselves are pinned under Node (``unit/static_ui/test_time_stamp.py``).
"""
from __future__ import annotations

import json as _json
import re
from datetime import datetime

import pytest
from playwright.sync_api import Page, expect

from tests.e2e.fixtures.waits import OVERLAY_OPEN_MS
from tests.e2e.session.test_session_mode_toggle import (
    _mock_git_status,
    _mock_sessions_list,
    _row,
    _session_row,
)

pytestmark = pytest.mark.iphone

_SID = "sid-timestamps-3083"


def _local(day: int, hour: int) -> datetime:
    """An instant on the viewer's December 2026 (the browser shares the host's zone)."""
    return datetime(2026, 12, day, hour, 30).astimezone()


def _entries() -> list:
    out = []
    for i, day in enumerate((9, 10, 11)):
        for j, kind in enumerate(("user", "assistant")):
            out.append({
                "kind": kind, "timestamp": _local(day, 9).isoformat(), "text": f"message {day}",
                "truncated": False, "sidechain": False, "offset": 100 * (2 * i + j + 1),
            })
    return out


def test_a_message_says_how_old_it_is(authed_page: Page, base_url: str) -> None:
    page = authed_page
    page.set_viewport_size({"width": 390, "height": 844})
    page.clock.set_fixed_time(_local(11, 15))
    _mock_git_status(page)
    _mock_sessions_list(page, [_session_row(_SID, kind="remote", agent="claude", title="Ages")])
    body = {
        "available": True, "source": "native", "reason": None, "session_id": _SID,
        "next_cursor": None, "entries": _entries(), "tail": 900, "size": 901,
        "tool_errors": "reported",
    }
    page.route(
        re.compile(r".*/api/claude-code/sessions/" + _SID + r"/transcript(\?.*)?$"),
        lambda route: route.fulfill(
            status=200, content_type="application/json", body=_json.dumps(body)),
    )
    page.goto(base_url, wait_until="domcontentloaded")
    _row(page, _SID).locator(".session-open").click()
    expect(page.locator("#terminalOverlay")).to_be_visible(timeout=OVERLAY_OPEN_MS)

    clock = r"\d{1,2}[:.]\d{2}.*"
    for where in (".tr-user .tr-prompt-foot time", ".tr-assistant .tr-turn-summary time"):
        stamps = page.locator("#transcriptList " + where)
        expect(stamps).to_have_text([
            "Dec 9",
            re.compile("^Yesterday · " + clock + "$"),
            re.compile("^" + clock + "$"),
        ])
        expect(stamps.first).to_have_attribute("title", re.compile(r"2026.*" + clock))

    turn = page.locator("#transcriptList .tr-assistant").first
    stamp = turn.locator(".tr-turn-summary time")
    stamp.dispatch_event("pointerdown", {"pointerType": "touch"})
    expect(stamp).to_have_text(stamp.get_attribute("title"))
    stamp.dispatch_event("pointerup", {"pointerType": "touch"})
    stamp.dispatch_event("click")
    expect(turn).to_have_js_property("open", True)

    page.clock.set_fixed_time(_local(12, 0))
    expect(page.locator("#transcriptList .tr-user .tr-prompt-foot time").nth(2)).to_have_text(
        re.compile("^Yesterday · " + clock + "$"), timeout=15_000)

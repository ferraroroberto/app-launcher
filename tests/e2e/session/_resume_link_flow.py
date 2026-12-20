"""The ``#resume/<conversation-id>`` deep link (#3263), driven inside the
detached-session test (budget: no node of its own).

Another app's link to a Claude conversation opens the live session on it,
launches a past one resumed, and toasts an unknown id. The unknown id arrives
in the page URL (boot's path); the live and past ones as a hash change on the
open page. Every route is installed before ``goto()`` (#510). The live
session is the host test's detached one, so the view opens in Chat with no
PTY to stream, and so does the launched one.
"""

from __future__ import annotations

import json
import re
from urllib.parse import parse_qs, urlparse

from playwright.sync_api import Page, expect

from tests.e2e.fixtures.waits import OVERLAY_OPEN_MS

LIVE_CID = "aaaaaaaa-1111-2222-3333-444444444444"
PAST_CID = "bbbbbbbb-1111-2222-3333-444444444444"
UNKNOWN_CID = "cccccccc-1111-2222-3333-444444444444"
_NEW_SID = "sid-resume-link-new"


def install(page: Page, live_row: dict, transcript_body, resolves: list, launches: list) -> None:
    """Stub the resolve and launch routes; ``live_row`` is the session the
    live link opens, ``transcript_body(sid)`` the host test's transcript."""
    new_row = dict(live_row, session_id=_NEW_SID, manual_title="Resumed demo")
    page.route(re.compile(r".*/api/claude-code/sessions/" + _NEW_SID + r"/transcript(\?.*)?$"),
               lambda route: route.fulfill(status=200, content_type="application/json",
                                           body=json.dumps(transcript_body(_NEW_SID))))
    answers = {
        LIVE_CID: (200, {"conversation_id": LIVE_CID, "app_id": "modeproj", "name": "modeproj",
                         "live_sid": live_row["session_id"], "session": live_row,
                         "busy": False, "resumable": False}),
        PAST_CID: (200, {"conversation_id": PAST_CID, "app_id": "modeproj", "name": "modeproj",
                         "live_sid": None, "session": None, "busy": False, "resumable": True}),
        UNKNOWN_CID: (404, {"detail": f"This PC has no conversation {UNKNOWN_CID}"}),
    }

    def resolve(route):
        url = urlparse(route.request.url)
        cid = url.path.rsplit("/", 1)[-1]
        resolves.append((cid, parse_qs(url.query)))
        status, body = answers[cid]
        route.fulfill(status=status, content_type="application/json", body=json.dumps(body))

    def launch(route):
        launches.append(route.request.post_data_json)
        route.fulfill(status=200, content_type="application/json",
                      body=json.dumps({"launched": "modeproj", "mode": "pty", "session": new_row}))

    page.route(re.compile(r".*/api/claude-code/resolve-conversation/[^/?]+(\?.*)?$"), resolve)
    page.route(re.compile(r".*/api/apps/modeproj/launch$"), launch)


def boot_url(base_url: str) -> str:
    """The host test's page URL, carrying the unknown id's link."""
    return f"{base_url}/#resume/{UNKNOWN_CID}"


def check_boot(page: Page, resolves: list) -> None:
    """The boot link toasted and opened nothing; its hash is spent."""
    expect(page.locator("#toast")).to_contain_text(f"This PC has no conversation {UNKNOWN_CID[:8]}…")
    expect(page.locator("#terminalOverlay")).to_be_hidden()
    assert page.evaluate("location.hash") == ""
    assert resolves[0] == (UNKNOWN_CID, {})


def drive(page: Page, launches: list, resolves: list) -> None:
    """With the view closed: a live link opens its session and launches
    nothing; a past one launches its project resumed, in the page."""
    overlay = page.locator("#terminalOverlay")
    transcript = page.locator("#transcriptList .tr-user").first

    page.evaluate(f"location.hash = '#resume/{LIVE_CID}'")
    expect(overlay).to_be_visible(timeout=OVERLAY_OPEN_MS)
    expect(overlay).to_have_attribute("data-mode", "chat")
    assert launches == []

    page.locator("#terminalBack").click()
    expect(overlay).to_be_hidden()
    page.evaluate(f"location.hash = '#resume/{PAST_CID}?project=modeproj'")
    expect(overlay).to_be_visible(timeout=OVERLAY_OPEN_MS)
    expect(transcript).to_be_visible()
    assert len(launches) == 1
    sent = launches[0]
    assert sent["resume_id"] == PAST_CID and sent["agent"] == "claude" and sent["mode"] == "pty"
    assert sent["in_page"] is True
    assert resolves[-1] == (PAST_CID, {"project": ["modeproj"]})

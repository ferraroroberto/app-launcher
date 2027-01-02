"""⋮ → Download snapshot: one offline HTML file of a session's conversation.

Pinned here: the file is saved by Save snapshot's own tap, holds every
transcript page (not only the one Chat loaded), the full text of a capped
reply, the images and the decision card, and no tool call, tool result,
thinking or sidechain text. Opened from disk it has no script, makes no
request, and its Chat / Terminal switch works. The pure parts are
``tests/js/session/snapshot_model.test.mjs``.
"""

from __future__ import annotations

import base64
import json as _json
import re
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest
from playwright.sync_api import Page, expect

from tests.e2e.fixtures.ui import open_session_row, stub_session_mirror
from tests.e2e.session.test_session_mode_toggle import (
    _mock_git_status,
    _mock_sessions_list,
    _row,
    _session_row,
)
from tests.e2e.session.test_session_transcript import _menu_item

pytestmark = pytest.mark.smoke

_SID = "sid-snapshot-demo"
_WEB = "https://claude.ai/code/session_demo_snapshot"
_LEFT_OUT = "LEFT-OUT-OF-THE-SNAPSHOT"
_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhWpEBwAAAABJRU5ErkJggg=="
)


def _entry(kind: str, text: str, offset: int, **extra) -> dict:
    return {"kind": kind, "timestamp": f"2026-11-03T12:00:{offset % 60:02d}Z", "text": text,
            "truncated": False, "sidechain": False, "offset": offset, **extra}


def _tool(name: str, offset: int, **extra) -> dict:
    return {"kind": "tool_call", "timestamp": "2026-11-03T12:00:40Z", "name": name,
            "summary": _LEFT_OUT, "result": _LEFT_OUT, "result_truncated": False,
            "sidechain": False, "offset": offset, **extra}


_OLDEST = [
    _entry("user", "OLDEST prompt: where is the login bug?", 0),
    _entry("assistant", "It is in **the redirect**. See [the note](https://example.com/note).", 10),
]

_NEWEST = [
    _entry("user", "NEWEST prompt, with a screenshot", 501, images=[{"offset": 501, "n": 0}]),
    {"kind": "thinking", "timestamp": "2026-11-03T12:00:41Z", "text": _LEFT_OUT, "sidechain": False},
    _tool("Bash", 510),
    {"kind": "tool_result", "timestamp": "2026-11-03T12:00:42Z", "text": _LEFT_OUT, "tool_use_id": "x"},
    {"kind": "system", "timestamp": "2026-11-03T12:00:43Z", "text": _LEFT_OUT, "sidechain": False},
    _entry("assistant", _LEFT_OUT, 520, sidechain=True),
    _tool("AskUserQuestion", 530, call_id="ask-1", answers={"Which fix?": "Await it"}, questions=[{
        "question": "Which fix?", "header": "Fix", "multiSelect": False,
        "options": [{"label": "Await it", "description": "add the await"},
                    {"label": "Retry it", "description": "wrap it"}],
    }]),
    _entry("assistant", "Capped reply", 540, truncated=True),
]


def _json_route(route, body: dict) -> None:
    route.fulfill(status=200, content_type="application/json", body=_json.dumps(body))


def _transcript(route) -> None:
    url = urlparse(route.request.url)
    if url.path.endswith("/transcript/image"):
        route.fulfill(status=200, content_type="image/png", body=_PNG)
        return
    if url.path.endswith("/transcript/entry"):
        _json_route(route, {"available": True, "reason": None,
                            "text": "Capped reply, now in FULL-LENGTH form.", "truncated": False})
        return
    query = parse_qs(url.query)
    base = {"available": True, "source": "native", "reason": None, "session_id": _SID,
            "log_id": "demo", "tool_errors": "reported", "tail": 600, "size": 601}
    if "after" in query:
        _json_route(route, {**base, "changed": False, "entries": [], "pending": []})
    elif "before" in query:
        _json_route(route, {**base, "entries": _OLDEST, "next_cursor": None})
    else:
        _json_route(route, {**base, "entries": [dict(e) for e in _NEWEST], "next_cursor": 500})


def _open_in_terminal(page: Page, base_url: str) -> None:
    _mock_git_status(page)
    row = _session_row(_SID, kind="pty", agent="claude", title="Snapshot demo")
    row.update(model="Opus", web_url=_WEB)
    _mock_sessions_list(page, [row])
    page.route(re.compile(r".*/api/claude-code/sessions/" + _SID + r"/transcript.*"), _transcript)
    page.goto(base_url, wait_until="domcontentloaded")
    stub_session_mirror(page)
    open_session_row(page, _row(page, _SID), mode="terminal")


# A tablet's width: the phone's menu has no Download snapshot.
@pytest.mark.browser_context_args(viewport={"width": 820, "height": 1180})
@pytest.mark.iphone
def test_the_snapshot_holds_the_whole_conversation_and_runs_nothing(
    authed_page: Page, base_url: str, tmp_path: Path
) -> None:
    page = authed_page
    _open_in_terminal(page, base_url)

    # The menu is shared: the item is there in Terminal and in Chat.
    expect(_menu_item(page, "Download snapshot")).to_be_visible()
    page.keyboard.press("Escape")
    page.locator("#sessionModeChat").click()
    expect(page.locator("#transcriptList .tr-prompt-item").first).to_be_visible()
    _menu_item(page, "Download snapshot").click()
    save = page.locator("#snapshotSave")
    expect(save).to_be_enabled()
    expect(page.locator("#snapshotSummary")).to_contain_text("4 messages")
    expect(page.locator("#snapshotNotes")).to_be_empty()
    with page.expect_download() as caught:
        save.click()
    name = caught.value.suggested_filename
    assert re.fullmatch(r"modeproj-Snapshot-demo-\d{8}-\d{4}\.html", name), name
    target = tmp_path / name
    caught.value.save_as(str(target))
    html = target.read_text(encoding="utf-8")

    for kept in ("OLDEST prompt", "NEWEST prompt", "FULL-LENGTH", "Which fix?",
                 "data:image/png;base64,", "?session=" + _SID, _WEB):
        assert kept in html, kept
    assert _LEFT_OUT not in html
    assert "<script" not in html.lower()
    assert "<button" not in html.lower()

    offline = page.context.new_page()
    requests: list = []
    offline.on("request", lambda r: requests.append(r.url))
    offline.goto(target.as_uri())
    chat = offline.locator(".snap-view-chat")
    terminal = offline.locator(".snap-view-term")
    expect(chat).to_be_visible()
    expect(terminal).to_be_hidden()
    # The app's own rules came with it: the prompt is a bordered bubble.
    bubble = chat.locator("div.tr-bubble").first
    assert bubble.evaluate("el => getComputedStyle(el).borderTopStyle") == "solid"
    ground = "() => getComputedStyle(document.body).backgroundColor"
    offline.emulate_media(color_scheme="light")
    light = offline.evaluate(ground)
    offline.emulate_media(color_scheme="dark")
    assert offline.evaluate(ground) != light
    thumb = chat.locator(".snap-shot label").first
    small = thumb.bounding_box()["width"]
    thumb.click()
    assert thumb.bounding_box()["width"] > small * 1.5
    offline.locator('label[for="snap-term"]').click()
    expect(terminal).to_be_visible()
    expect(chat).to_be_hidden()
    expect(terminal).to_contain_text("OLDEST prompt")
    expect(terminal).to_contain_text("FULL-LENGTH")
    assert [u for u in requests if not u.startswith(("file:", "data:"))] == []
    offline.close()

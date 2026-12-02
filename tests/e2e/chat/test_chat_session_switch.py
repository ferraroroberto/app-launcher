"""A slow first page for one session never draws under another (#2791).

`seq` restarts at 0 in each session's view, so session A's first read and
session B's first read both carry seq 1. The page guard has to compare the
view the read started for, not the number alone.

The first page of A is held on the wire (a slow connection), B is opened in
its place, and only then is A's page let through.
"""

from __future__ import annotations

import pytest
from playwright.sync_api import Page, expect

from tests.e2e.chat._support import (
    _OTHER_SID,
    _SID,
    _mock_sessions_list,
    _open_chat,
    _Transcript,
    _turn,
)
from tests.e2e.fixtures.waits import flush_requests, wait_until

pytestmark = pytest.mark.smoke


def _settle(page: Page) -> None:
    """Return after the page has had a turn to act on a response it was just
    handed: the sentinel is queued behind it, then two frames."""
    flush_requests(page)
    page.evaluate(
        "() => new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))"
    )


@pytest.mark.iphone
def test_a_late_first_page_is_dropped_after_another_session_opens(
    authed_page: Page, base_url: str
) -> None:
    page = authed_page
    _mock_sessions_list(page)
    a = _Transcript(page, _SID)
    a.append(_turn("user", "question asked in session A", 100),
             _turn("assistant", "answer from session A", 200))
    b = _Transcript(page, _OTHER_SID)
    b.append(_turn("user", "question asked in session B", 100),
             _turn("assistant", "answer from session B", 200))
    page.goto(f"{base_url}/", wait_until="domcontentloaded")

    a.hold_pages = True
    _open_chat(page, _SID)
    wait_until(page, lambda: a.held_pages, "session A's first page read")

    page.locator("#terminalBack").click()
    expect(page.locator("#terminalOverlay")).to_be_hidden()
    _open_chat(page, _OTHER_SID)
    chat = page.locator("#transcriptList")
    expect(chat).to_contain_text("answer from session B")

    a.release_pages()
    _settle(page)
    expect(chat).to_contain_text("answer from session B")
    expect(chat).not_to_contain_text("answer from session A")
    expect(chat).not_to_contain_text("question asked in session A")

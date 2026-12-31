"""A session name too long for its box ends in "…" and can still be read whole.

In the Sessions list and the session header: a mouse gets a popover on hover,
a touch screen a toast on tap (WebKit/iPhone projection), and a tap elsewhere
on the row still opens the session. A name that fits shows nothing extra.
Hermetic: the sessions fetch is mocked before ``goto``.
"""
from __future__ import annotations

import pytest
from playwright.sync_api import Page, expect

from tests.e2e._geometry import apply_matrix_leg
from tests.e2e.code.test_coding_chief import _mock_sessions
from tests.e2e.code.test_session_bar_matches_code_header import _PLAIN_SESSION
from tests.e2e.fixtures.ui import stub_session_mirror

pytestmark = [pytest.mark.smoke, pytest.mark.iphone]

_LONG = ("demo#52 Data model: real links between companies, offers, contacts, "
         "interviews and every follow-up that is still waiting for an answer")
_CLIPPED = "el => el.scrollWidth > el.clientWidth && getComputedStyle(el).textOverflow === 'ellipsis'"


def test_shortened_session_name_is_readable_whole(
    authed_page: Page, base_url: str, browser_name: str,
) -> None:
    touch = browser_name == "webkit"
    page = authed_page
    _mock_sessions(page, [
        dict(_PLAIN_SESSION, session_id="s-long", manual_title=_LONG),
        dict(_PLAIN_SESSION, session_id="s-short", manual_title="demo#1 short"),
    ])
    stub_session_mirror(page)
    page.goto(f"{base_url}/", wait_until="domcontentloaded")
    apply_matrix_leg(page, 390 if touch else 1000, "light")

    name = page.locator('#sessionsList li[data-session-id="s-long"] .name')
    short = page.locator('#sessionsList li[data-session-id="s-short"] .name')
    popover, toast = page.locator(".name-popover"), page.locator("#toast")
    overlay = page.locator("#terminalOverlay")
    expect(name).to_have_text(_LONG)
    assert name.evaluate(_CLIPPED), "the long name must end in an ellipsis"
    expect(page.get_by_role("button", name=f"Open {_LONG}")).to_have_count(1)

    def reveal(target) -> None:
        if touch:
            target.tap()
            expect(toast).to_have_text(_LONG)
            expect(popover).to_be_hidden()
        else:
            target.hover()
            expect(popover).to_be_visible()
            expect(popover).to_have_text(_LONG)
            page.mouse.move(0, 0)
            expect(popover).to_be_hidden()

    reveal(name)
    expect(overlay).to_be_hidden()

    if not touch:
        short.hover()
        expect(popover).to_be_hidden()
    short.click()  # a name that fits is part of the row
    expect(overlay).to_be_visible()
    page.locator("#terminalBack").click()
    expect(overlay).to_be_hidden()

    page.locator('#sessionsList li[data-session-id="s-long"] .action-row-meta').click()
    expect(overlay).to_be_visible()
    header = page.locator("#terminalTitle .terminal-title-text")
    expect(header).to_have_text(_LONG)
    assert header.evaluate(_CLIPPED), "the header name must end in an ellipsis"
    if touch:
        page.evaluate("() => { document.getElementById('toast').hidden = true; }")
    reveal(header)

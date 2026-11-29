"""Back during a cold attach leaves the session view closed.

``attachTerminalPane`` awaits the terminal token and the xterm download. The
xterm script is held until after Back, so the attach resumes on a closed view.
A synthetic sid is enough: the overlay opens before any PTY is reached.
"""

from __future__ import annotations

import re

import pytest
from playwright.sync_api import Page, Route, expect

from tests.e2e.fixtures.waits import OVERLAY_OPEN_MS, wait_until

# unbundled: the final wait shares the live xterm loader's pending promise.
pytestmark = [pytest.mark.smoke, pytest.mark.unbundled]


def test_back_while_attaching_keeps_the_view_closed(authed_page: Page, base_url: str) -> None:
    page = authed_page
    held: list[Route] = []
    page.route(re.compile(r".*/static/vendor/xterm\.js(\?.*)?$"), lambda route: held.append(route))
    page.goto(f"{base_url}/?session=s-back-while-attaching", wait_until="domcontentloaded")

    overlay = page.locator("#terminalOverlay")
    expect(page.locator("#terminalStatus")).to_contain_text("Connecting", timeout=OVERLAY_OPEN_MS)
    wait_until(page, lambda: bool(held), "the held xterm download")

    page.locator("#terminalBack").click()
    expect(overlay).to_be_hidden()

    # Returns after the attach's own await of the same load has resumed.
    held[0].continue_()
    page.evaluate("async () => (await import('/static/terminal/xterm-loader.js')).loadXterm()")
    expect(overlay).to_be_hidden()

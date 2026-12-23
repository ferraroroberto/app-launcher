"""Regression pin for #253 — unified stop button + kill from terminal view.

Two iPhone bites in one issue:

1. Each running-sessions row has exactly **one** 🛑 Stop-and-kill button
   (the old ⏹ "leave window open" + ⏏ "stop & close" pair collapsed to one).
2. The in-page terminal view can stop its session without going back to the
   list first. Killing it returns to the list (the overlay hides). Since
   #981 the kill lives in the bar's ⋮ session menu (Rename · Copy link ·
   Stop and kill) instead of a permanent ✕ beside the back arrow.

Complements ``test_smoke.py``'s per-row button assertion; this one drives
the terminal-view kill end to end.

One test covers both (the row-stop and bar-anatomy checks were folded into the
kill test by #1515, which shared its stub launch and overlay open). It opens
the terminal by tapping the session row, which is an *in-page*
terminal only on a touch (phone) client now — a desktop browser opens a
dedicated PC Edge mirror window instead (issue #282). So it runs on the
iPhone (WebKit) projection, where the in-page terminal view it exercises is
the real behaviour; the desktop row-tap is covered by
``test_edge_mirror_close.py``.

The same in-page open carries the #241 pin, formerly
``test_inpage_terminal_not_mirror.py``: a terminal opened in the page over
loopback is not the PC mirror (see ``_assert_inpage_open_is_not_the_mirror``).
"""

from __future__ import annotations

import os

import pytest
from playwright.sync_api import Page, expect

from tests.e2e._readaloud_menu import stub_hub_health, wait_for_hub_probe
from tests.e2e.fixtures.ui import open_session_row
from tests.e2e.fixtures.waits import BUILD_READOUT_MS

pytestmark = [pytest.mark.smoke, pytest.mark.iphone]

# How long to wait for the terminal overlay to hide after a kill (issue #286).
# stopSession() awaits the *entire* /stop POST, which on the host runs the
# graceful quit's grace window (``STOP_GRACE_SECONDS`` = 5 s) then the
# force-fallback before responding; only then does the client hide the overlay.
# So the hide budget is network + up to 5 s grace + force + shutdown signal +
# network — a fixed 12 s could be exceeded on a loaded WebKit/iPhone projection,
# the same timing-flake class as the PTY-input-delivery tests (#58/#184). Env-
# tunable like ``E2E_LOG_POLL_DEADLINE_MS`` so a loaded machine can get
# headroom without slowing the local pass.
_STOP_OVERLAY_HIDE_MS = int(os.environ.get("E2E_STOP_OVERLAY_HIDE_MS", "20000"))


def _skip_unless_phone(browser_name: str) -> None:
    # conftest projects WebKit onto an iPhone (coarse pointer → in-page
    # terminal); the Chromium desktop projection mirrors the row-tap (#282).
    if browser_name != "webkit":
        pytest.skip(
            "in-page terminal view via row-tap is phone-only since #282; the "
            "desktop row-tap opens a mirror window"
        )


def _assert_inpage_open_is_not_the_mirror(page: Page, sid: str) -> None:
    """Regression pin for #241 — an in-page loopback terminal is NOT the mirror.

    The bug: ``terminal.js`` decided "this is the launcher-spawned PC mirror
    window" purely from the connection origin (``state.status.terminal.reason
    === 'loopback'``). But a human's own desktop Chrome opened at
    ``https://127.0.0.1:8445`` is *also* loopback, so it was mis-classified as
    the mirror — and on Stop & Close the cooperative ``{"type":"shutdown"}``
    frame routed to ``close-mirror`` and ``window.close()``'d the user's actual
    Chrome window.

    The fix: a page is the mirror only when it was opened via the
    ``?terminal=<sid>`` deep-link (``state.isMirrorWindow``) *and* is loopback.
    The test opens the session in-app, by its row, with no deep-link, after
    ``/api/status`` resolved (so the loopback reason is in), and checks the
    page is a normal terminal: the docked composer is shown (it is hidden only
    in the PC mirror window) and the unique mirror ``document.title`` is never
    set. It is the mirror image of
    ``test_compose_bar.py::test_compose_button_hidden_in_mirror`` and
    complements ``tests/js/terminal_module_helpers.test.mjs``'s routeFrame
    probe (``routeFrame(_, isMirror=false)`` → ``swallow``, never
    ``close-mirror``).
    """
    expect(page.locator("#terminalComposeBar")).to_be_visible()
    assert page.title() != f"app-launcher-mirror-{sid}", (
        "an in-page loopback terminal must not take the mirror window title — "
        "it was mis-classified as the PC mirror (issue #241)"
    )


def test_kill_from_terminal_view_stops_and_returns_to_list(
    authed_page: Page, base_url: str, launched_pty_session: str, browser_name: str
) -> None:
    _skip_unless_phone(browser_name)
    # No ?terminal deep-link, exactly how a browser sits on the launcher. The
    # terminal must open *after* /api/status resolved: its loopback reason is
    # the signal the #241 bug keyed off, and with a null status both old and
    # new code compute isMirror=false, making that pin pass vacuously. boot()
    # fetches its panels concurrently (#1258), so wait on /api/status itself.
    with authed_page.expect_response(
        lambda r: r.url.endswith("/api/status"), timeout=10_000
    ) as status:
        authed_page.goto(base_url, wait_until="domcontentloaded")
    status.value.finished()
    expect(authed_page.locator("#buildReadout")).to_contain_text(
        "Build:", timeout=BUILD_READOUT_MS
    )

    # Scope to the session this test launched (issue #260) — never ".first".
    pty_row = authed_page.locator(
        f'#sessionsList li.session-item[data-session-id="{launched_pty_session}"]'
    )
    expect(pty_row).to_be_visible(timeout=8_000)
    # The row's stop is the one inside its kebab menu (#1025) — the unified
    # 🛑 (issue #253). It is never a control loose on the row itself, and
    # the menu stays closed until the kebab is tapped.
    row_menu = authed_page.locator(".session-menu")
    expect(row_menu).to_be_hidden()
    pty_row.locator(".session-kebab").click()
    expect(row_menu.locator("[data-item=action-stop-close]")).to_have_count(1)
    authed_page.keyboard.press("Escape")
    expect(row_menu).to_be_hidden()
    expect(pty_row.locator(".action-stop:not([data-item=action-stop-close])")).to_have_count(0)
    expect(pty_row.locator(".row-actions > [data-item=action-stop-close]")).to_have_count(0)

    stub_hub_health(authed_page)
    open_session_row(authed_page, pty_row, "terminal")
    _assert_inpage_open_is_not_the_mirror(authed_page, launched_pty_session)

    # One tap stops — stopSession() no longer guards with a confirm() dialog
    # (issue #253 follow-up); a stray dialog would mean the guard came back.
    authed_page.on("dialog", lambda d: pytest.fail(f"unexpected dialog: {d.message}"))

    # The icon-only back arrow and the ⋮ session menu live in the bar; the
    # old permanent ✕ and ↓ are gone from it (#981).
    expect(authed_page.locator("#terminalBack")).to_be_visible()
    expect(authed_page.locator("#terminalMenu")).to_be_visible()
    expect(authed_page.locator("#terminalKill")).to_have_count(0)
    expect(authed_page.locator("#terminalJumpEnd")).to_have_count(0)

    # ⋮ opens Rename · Copy link · Changed files (#1349) · Background tasks · Links ·
    # Read aloud · Summarize & read (hub up) · Compact (#1218) — all for a
    # Claude session — · Hand to chief · Stop · Stop and kill, in that order.
    wait_for_hub_probe(authed_page)
    authed_page.locator("#terminalMenu").click()
    menu = authed_page.locator(".terminal-menu")
    expect(menu).to_be_visible()
    expect(menu.locator(".row-menu-label")).to_have_text(
        ["Rename", "Copy link", "Download snapshot", "Changed files", "Show repo diff", "Background tasks", "Links", "Read aloud", "Summarize & read", "Compact", "Hand to chief", "Stop", "Stop and kill"]
    )
    # The overlay's own copy of the unified stop (#253) — the same path the
    # row menu's Stop calls, reached from inside the session view.
    expect(menu.locator("[data-item=action-stop-close]")).to_have_count(1)
    expect(authed_page.locator("#terminalMenu")).to_have_attribute(
        "aria-expanded", "true"
    )

    # Two taps from the terminal since #981, and since #1025 the only taps
    # there are: ⋮, then Stop and kill. The menu is already open from the
    # check above (#1515 folded that test in), so tap Stop and kill straight.
    authed_page.get_by_role("menuitem", name="Stop and kill session").click()

    # The stop POST waits out the graceful-then-force window on the host;
    # on success stopSession() hides the overlay (we were viewing the
    # session it stopped). to_be_hidden() (not wait_for_selector, which
    # waits for *visibility*) is what asserts the overlay closed. The budget
    # must exceed the host's worst-case stop window (grace + force) plus the
    # two network hops on a loaded runner — env-tunable for CI headroom (#286).
    expect(authed_page.locator("#terminalOverlay")).to_be_hidden(
        timeout=_STOP_OVERLAY_HIDE_MS
    )

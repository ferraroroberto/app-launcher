"""Composer attach progress (#1354): a multi-file pick says what it is doing.

The image button swaps to an hourglass over "N/M" and a status line above the
textarea reads "Uploading N of M · name" while the queue runs; a clean run
ends with no toast (#3090), one with a failure in one toast naming each; a file over the host's 12 MB
limit never leaves the browser; a second pick made mid-batch queues behind
the first, in pick order, with nothing sent twice; a tap on the busy image
button cancels the run (#1413) and the next pick works without a reload.

The upload endpoint is route-mocked and each request is held until the test
answers it (``HeldUploads``), so every state between two uploads is on screen
for as long as an assertion needs. Every file is named ``e2e-stub-…`` per
the marker in tests/e2e/fixtures/autoboot.py's leak check (#922), though nothing here
reaches the host. The composer under test is the terminal's — the same
``composer.js`` Chat and the Board drawer mount; the answer sheet's field
mount (which has no Send) has its own test in board/test_chief_answer_sheet.py.
"""

from __future__ import annotations

import re

import pytest
from playwright.sync_api import Page, expect

from tests.e2e.compose.test_compose_bar import (
    ATTACH_INPUT,
    COMPOSER,
    INPUT,
    _open_terminal,
    _PNG_1x1,
    _show_composer,
)
from tests.e2e.compose.test_voice_dictation import _MEDIA_MOCK
from tests.e2e.fixtures.dictation import force_mic_on
from tests.e2e.fixtures.ui import HeldUploads

pytestmark = [pytest.mark.smoke, pytest.mark.iphone]

_UPLOAD_ROUTE = re.compile(r".*/api/claude-code/sessions/[^/]+/image(?:\?.*)?$")
STATUS = f"{COMPOSER} .composer-upload-status"
IMAGE_BTN = f"{COMPOSER} .composer-image"


def _png(name: str) -> dict:
    return {"name": name, "mimeType": "image/png", "buffer": _PNG_1x1}


def _path(name: str) -> str:
    return f"E:/tmp/.launcher-tmp/{name}"


def _reset_message(page: Page) -> None:
    """Empty the composer's message and the toast between two runs on one
    page, so what the next run shows (or does not) is its own."""
    page.locator(INPUT).fill("")
    page.evaluate("() => { document.getElementById('toast').textContent = ''; }")


def _ready(page: Page, base_url: str, sid: str) -> HeldUploads:
    held = HeldUploads(page, _UPLOAD_ROUTE)
    _open_terminal(page, base_url, sid)
    _show_composer(page)
    return held


def test_progress_shows_then_clears_and_a_second_pick_mid_batch_queues_in_order(
    authed_page: Page, base_url: str, launched_pty_session: str
) -> None:
    held = _ready(authed_page, base_url, launched_pty_session)
    _reset_message(authed_page)
    authed_page.locator(ATTACH_INPUT).set_input_files(
        files=[_png("e2e-stub-a.png"), _png("e2e-stub-b.png"), _png("e2e-stub-c.png")]
    )
    held.wait_for(1)
    status = authed_page.locator(STATUS)
    button = authed_page.locator(IMAGE_BTN)
    expect(status).to_have_text("Uploading 1 of 3 · e2e-stub-a.png")
    expect(button).to_have_class(re.compile(r"\bis-uploading\b"))
    expect(button).to_have_attribute("aria-busy", "true")
    expect(button.locator(".composer-upload-count")).to_have_text("1/3")
    expect(button.locator('use[href="#i-hourglass"]')).to_have_count(1)
    # The button is still tappable, and says what a tap does now (#1413).
    expect(button).to_be_enabled()
    expect(button).to_have_attribute("aria-label", "Cancel upload")
    # Progress must not steal focus: the keyboard stays up (#450).
    assert authed_page.evaluate(
        "() => document.activeElement && document.activeElement.classList.contains('composer-input')"
    )

    held.ok(0, _path("e2e-stub-a.png"))
    held.wait_for(2)
    expect(status).to_have_text("Uploading 2 of 3 · e2e-stub-b.png")
    expect(button.locator(".composer-upload-count")).to_have_text("2/3")
    held.ok(1, _path("e2e-stub-b.png"))
    held.wait_for(3)
    held.ok(2, _path("e2e-stub-c.png"))

    expect(status).to_be_hidden()
    expect(button).not_to_have_class(re.compile(r"\bis-uploading\b"))
    expect(button.locator('use[href="#i-paperclip"]')).to_have_count(1)
    expect(authed_page.locator(INPUT)).to_have_value(
        "\n\n".join(_path(n) for n in ("e2e-stub-a.png", "e2e-stub-b.png", "e2e-stub-c.png"))
    )
    # #3090: the run settles in the tick that hides the status, so an empty
    # toast here means none was raised.
    expect(authed_page.locator("#toast")).to_have_text("")

    # A second pick that lands while the first file is still uploading.
    _reset_message(authed_page)
    authed_page.locator(ATTACH_INPUT).set_input_files(
        files=[_png("e2e-stub-d.png"), _png("e2e-stub-e.png")]
    )
    held.wait_for(4)
    expect(status).to_have_text("Uploading 1 of 2 · e2e-stub-d.png")
    authed_page.locator(ATTACH_INPUT).set_input_files(files=[_png("e2e-stub-f.png")])
    expect(status).to_have_text("Uploading 1 of 3 · e2e-stub-d.png")
    assert held.count == 4, "a queued pick must not start beside the running upload"

    held.ok(3, _path("e2e-stub-d.png"))
    held.wait_for(5)
    held.ok(4, _path("e2e-stub-e.png"))
    held.wait_for(6)
    expect(status).to_have_text("Uploading 3 of 3 · e2e-stub-f.png")
    held.ok(5, _path("e2e-stub-f.png"))

    expect(status).to_be_hidden()
    expect(authed_page.locator(INPUT)).to_have_value(
        "\n\n".join(_path(n) for n in ("e2e-stub-d.png", "e2e-stub-e.png", "e2e-stub-f.png"))
    )
    expect(authed_page.locator("#toast")).to_have_text("")
    assert held.count == 6, "each file is uploaded exactly once"


def test_a_failure_mid_batch_is_named_and_an_oversize_file_never_leaves_the_browser(
    authed_page: Page, base_url: str, launched_pty_session: str
) -> None:
    held = _ready(authed_page, base_url, launched_pty_session)
    authed_page.locator(ATTACH_INPUT).set_input_files(
        files=[_png("e2e-stub-a.png"), _png("e2e-stub-b.png"), _png("e2e-stub-c.png")]
    )
    held.wait_for(1)
    held.ok(0, _path("e2e-stub-a.png"))
    held.wait_for(2)
    held.fail(1, "disk full")
    held.wait_for(3)
    held.ok(2, _path("e2e-stub-c.png"))

    toast = authed_page.locator("#toast")
    expect(toast).to_have_text("Uploaded 2 of 3 — 1 failed: e2e-stub-b.png (disk full)")
    expect(toast).to_have_class(re.compile(r"\berror\b"))
    expect(authed_page.locator(INPUT)).to_have_value(
        _path("e2e-stub-a.png") + "\n\n" + _path("e2e-stub-c.png")
    )
    expect(authed_page.locator(STATUS)).to_be_hidden()

    # A file over the host's limit is refused before any upload.
    _reset_message(authed_page)
    big = {"name": "e2e-stub-big.png", "mimeType": "image/png",
           "buffer": b"\0" * (13 * 1024 * 1024)}
    authed_page.locator(ATTACH_INPUT).set_input_files(files=[big, _png("e2e-stub-d.png")])
    # Only the small file is ever requested: the big one costs no bytes.
    held.wait_for(4)
    held.ok(3, _path("e2e-stub-d.png"))

    expect(toast).to_have_text(
        "Uploaded 1 of 2 — 1 failed: e2e-stub-big.png (13 MB, limit 12 MB)"
    )
    expect(authed_page.locator(INPUT)).to_have_value(_path("e2e-stub-d.png"))
    assert held.count == 4, "the oversize file must never be requested"


def test_a_tap_on_the_busy_button_cancels_and_a_fresh_pick_works(
    authed_page: Page, base_url: str, launched_pty_session: str
) -> None:
    """#1413: an upload that hangs used to strand the button busy until the
    app was closed. A second tap on it now aborts the upload in flight, drops
    the rest of the queue and puts the button back at rest with a toast; the
    held request is never answered, and a fresh pick then uploads normally,
    with no toast, so the mic takes a tap at once (#3090)."""
    authed_page.add_init_script(_MEDIA_MOCK)
    authed_page.route("**/api/transcribe/sessions", lambda route: None)
    held = _ready(authed_page, base_url, launched_pty_session)
    authed_page.locator(ATTACH_INPUT).set_input_files(
        files=[_png("e2e-stub-a.png"), _png("e2e-stub-b.png")]
    )
    held.wait_for(1)
    button = authed_page.locator(IMAGE_BTN)
    expect(button).to_have_attribute("aria-busy", "true")
    expect(button).to_have_attribute("aria-label", "Cancel upload")

    button.click()

    expect(authed_page.locator("#toast")).to_have_text("Upload cancelled")
    expect(button).not_to_have_attribute("aria-busy", "true")
    expect(button).not_to_have_class(re.compile(r"\bis-uploading\b"))
    expect(button).not_to_have_attribute("aria-label", "Cancel upload")
    expect(button.locator('use[href="#i-paperclip"]')).to_have_count(1)
    expect(authed_page.locator(STATUS)).to_be_hidden()
    # No picker or menu opened in place of the cancel.
    expect(authed_page.locator(".composer-menu")).to_have_count(0)
    expect(authed_page.locator(INPUT)).to_have_value("")
    assert held.count == 1, "the dropped file must never be requested"

    # A fresh pick, same page: it uploads and its path lands.
    _reset_message(authed_page)
    mic = authed_page.locator(f"{COMPOSER} .composer-mic")
    force_mic_on(authed_page, COMPOSER)
    authed_page.locator(ATTACH_INPUT).set_input_files(files=[_png("e2e-stub-c.png")])
    held.wait_for(2)
    held.ok(1, _path("e2e-stub-c.png"))
    expect(authed_page.locator(INPUT)).to_have_value(_path("e2e-stub-c.png"))
    expect(button).not_to_have_attribute("aria-busy", "true")
    expect(authed_page.locator("#toast")).to_have_text("")
    mic.click()
    expect(mic).to_have_attribute("aria-pressed", "true")

"""Turn a mounted composer's mic on where the box has no voice-transcriber."""

from __future__ import annotations

from playwright.sync_api import Page


def force_mic_on(page: Page, composer: str = "#terminalComposeBar") -> None:
    """Lift the availability gate (shared/voice-gate.js) off one composer's mic, for a
    test that stubs the recorder and the transcribe routes itself."""
    page.evaluate(
        "s => { const mic = document.querySelector(s);"
        " delete mic.dataset.micGate; mic.removeAttribute('aria-disabled'); }",
        f"{composer} .composer-mic",
    )

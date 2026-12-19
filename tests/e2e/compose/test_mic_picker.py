"""Holding the dictation mic picks the microphone for one take; a tap never does.

Browser leg of the picker (``shared/voice-mic-picker.js``). ``enumerateDevices``,
``getUserMedia`` and ``MediaRecorder`` are stubbed, because the gate's browsers
have no real inputs: the stub records each ``getUserMedia`` constraint and hands
back a stream whose track carries the device's name, which is what the take's
``[dictation] source:`` line reads. A picker run against two real inputs is not
possible on the gate's host, so these pins prove the constraint, the menu and the
fallbacks, not a Bluetooth headset.
"""

from __future__ import annotations

import json
import re

import pytest
from playwright.sync_api import Page, expect

from tests.e2e._audio_mock import RECORDER_BASE_JS
from tests.e2e._surface import surface
from tests.e2e.compose.test_voice_dictation import (
    _open_compose_with_record,
    _open_terminal,
)

pytestmark = pytest.mark.smoke

_MOCK = """
(() => {
  window.__gum = [];
  window.__devices = %s;
  const stream = (label) => ({
    getTracks: () => [{ stop: () => {} }],
    getAudioTracks: () => [{ label }],
  });
  navigator.mediaDevices = navigator.mediaDevices || {};
  navigator.mediaDevices.enumerateDevices = async () => window.__devices;
  navigator.mediaDevices.getUserMedia = async (constraints) => {
    window.__gum.push(constraints);
    const exact = constraints && constraints.audio && constraints.audio.deviceId
      && constraints.audio.deviceId.exact;
    if (!exact) return stream('Headset');
    const hit = window.__devices.find((d) => d.deviceId === exact);
    if (!hit) { const e = new Error('gone'); e.name = 'OverconstrainedError'; throw e; }
    return stream(hit.label);
  };
""" + RECORDER_BASE_JS + """  FakeRecorder.isTypeSupported = () => true;
  window.MediaRecorder = FakeRecorder;
})()
"""

_TWO = [
    {"kind": "audioinput", "deviceId": "default", "label": "Default - Headset", "groupId": "g1"},
    {"kind": "audioinput", "deviceId": "id-headset", "label": "Headset", "groupId": "g1"},
    {"kind": "audioinput", "deviceId": "id-builtin", "label": "Built-in microphone", "groupId": "g2"},
]
_ONE = _TWO[:2]


def _open(page: Page, base_url: str, sid: str, devices: list[dict]) -> tuple[Page, list[str]]:
    lines: list[str] = []
    page.on("console", lambda m: lines.append(m.text) if m.type == "info" else None)
    page.add_init_script(_MOCK % json.dumps(devices))
    page.route("**/api/transcribe/sessions", lambda route: route.fulfill(status=503, body="nope"))
    page.route(
        "**/api/transcribe",
        lambda route: route.fulfill(
            status=200, content_type="application/json", body='{"transcript": "", "silent": true}'
        ),
    )
    _open_terminal(page, base_url, sid)
    _open_compose_with_record(page)
    return page, lines


def _hold(page: Page) -> None:
    mic = page.locator("#terminalComposeBar .composer-mic")
    mic.hover()
    page.mouse.down()


def test_holding_the_mic_picks_the_microphone_for_that_take_only(
    authed_page: Page, base_url: str, launched_pty_session: str
) -> None:
    """Tap = default, hold = menu, a pick lasts one take, and every refusal still records."""
    page, lines = _open(authed_page, base_url, launched_pty_session, _TWO)
    mic = page.locator("#terminalComposeBar .composer-mic")
    menu = page.locator('[data-surface="terminal.mic-menu"]')
    rec = re.compile(r"\brecording\b")

    mic.click()  # a tap: the default input, no picker
    expect(mic).to_have_class(rec)
    expect(menu).to_have_count(0)
    mic.click()
    expect(mic).not_to_have_class(rec)

    _hold(page)
    expect(menu).to_be_visible()
    items = menu.locator(".row-menu-item")
    assert items.all_inner_texts() == ["Headset (default)", "Built-in microphone"]
    surface(page, "terminal.mic-menu")
    page.mouse.up()  # the click that ends a hold is not a tap
    expect(menu).to_be_visible()
    assert len(page.evaluate("window.__gum")) == 1
    items.nth(1).click()
    expect(mic).to_have_class(rec)
    mic.click()
    expect(mic).not_to_have_class(rec)

    mic.click()  # the next tap is back on the default
    expect(mic).to_have_class(rec)
    mic.click()
    expect(mic).not_to_have_class(rec)

    _hold(page)  # unplugged between the pick and the grant: the default, with a toast
    expect(menu).to_be_visible()
    page.mouse.up()
    page.evaluate("window.__devices = window.__devices.filter((d) => d.deviceId !== 'id-builtin')")
    menu.locator(".row-menu-item").nth(1).click()
    expect(page.locator(".toast")).to_contain_text("recording from the default one")
    expect(mic).to_have_class(rec)
    mic.click()
    expect(mic).not_to_have_class(rec)

    _hold(page)  # one microphone left: nothing to choose, so the hold records at once
    expect(mic).to_have_class(rec)
    page.mouse.up()
    expect(menu).to_have_count(0)
    mic.click()  # the hold's own click did not stop the take; this tap does
    expect(mic).not_to_have_class(rec)

    exact = {"audio": {"deviceId": {"exact": "id-builtin"}}}
    assert page.evaluate("window.__gum") == [
        {"audio": True}, exact, {"audio": True}, exact, {"audio": True}, {"audio": True},
    ]
    assert [t for t in lines if "[dictation] source:" in t] == [
        "[dictation] source: Headset (default)",
        "[dictation] source: Built-in microphone (picked)",
        "[dictation] source: Headset (default)",
        "[dictation] source: Headset (default)",
        "[dictation] source: Headset (default)",
    ]

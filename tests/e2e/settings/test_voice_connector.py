"""Settings > Security > Voice connector: the master switch, one switch and
address per assistant, and the recent calls; switching on and off; arming and
disarming the window in which it may act.

Hermetic: every ``/api/voice-connector`` route is answered by the mock, so no
config or armed window is written and no port is probed. It measures that each assistant's row
(a long address beside a Copy button and a switch) stays inside the sheet, so
it also runs on WebKit/iPhone.
"""

from __future__ import annotations

import json
import re

import pytest
from playwright.sync_api import Page, expect

from tests.e2e._surface import surface
from tests.e2e.fixtures.ui import open_settings
from tests.e2e.fixtures.waits import stable_eval

pytestmark = [pytest.mark.smoke, pytest.mark.iphone]

_VENDORS = [("claude", "Claude"), ("grok", "Grok"), ("chatgpt", "ChatGPT"), ("gemini", "Gemini")]
# A long, fictional hostname: the row must wrap it, not overflow the sheet.
_HOST = "voice-connector-for-a-very-long-example-hostname.example.com"


def _json(route, body: dict) -> None:
    route.fulfill(status=200, content_type="application/json", body=json.dumps(body))


def _state(enabled: bool, grok: bool) -> dict:
    return {
        "enabled": enabled, "state": "on" if enabled else "off", "problems": [],
        "vendors": [{"id": vid, "label": label, "on": vid == "claude" or (vid == "grok" and grok),
                     "url": f"https://{_HOST}/{vid}/mcp"} for vid, label in _VENDORS],
        "calls": [{"time": "2026-12-17T18:00:00+00:00", "vendor": "claude", "tool": "list_sessions",
                   "verdict": "ok", "duration_ms": 42.0, "text_length": 0, "session": "-"},
                  {"time": "2026-12-17T18:01:00+00:00", "vendor": "claude", "tool": "read_output",
                   "verdict": "ok", "duration_ms": 80.0, "text_length": 0, "session": "1a2b3c4d"}],
        "calls_readable": True,
    }


_INSIDE = """el => {
  const sheet = el.closest('.detail-card').getBoundingClientRect();
  const r = el.getBoundingClientRect();
  return r.width > 0 && r.left >= sheet.left - 1 && r.right <= sheet.right + 1;
}"""


def test_voice_connector_switches_and_calls(authed_page: Page, base_url: str) -> None:
    page = authed_page
    current = {"enabled": False, "grok": False}
    window = {"armed": False, "seconds_left": 0, "armed_until": None}
    posts: list = []

    def _read(route):
        _json(route, {**_state(current["enabled"], current["grok"]), "armed": dict(window)})

    def _arm(route):
        arming = route.request.url.endswith("/arm")
        posts.append("arm" if arming else "disarm")
        window.update(armed=arming, seconds_left=12 * 3600 if arming else 0,
                      armed_until=1_900_000_000 if arming else None)
        _json(route, dict(window))

    def _switch(route):
        body = route.request.post_data_json
        posts.append(body)
        if body["target"] == "master":
            current["enabled"] = body["on"]
        else:
            current[body["target"]] = body["on"]
        _json(route, {"target": body["target"], "on": body["on"],
                      "confirmed": True if body["target"] == "master" else None, "problems": []})

    page.route(re.compile(r".*/api/voice-connector$"), _read)
    page.route(re.compile(r".*/api/voice-connector/switch$"), _switch)
    page.route(re.compile(r".*/api/voice-connector/(arm|disarm)$"), _arm)
    page.goto(base_url, wait_until="domcontentloaded")
    open_settings(page)

    expect(page.locator('[data-settings-value="voice-connector"]')).to_have_text("Off")
    page.locator('[data-sheet="voiceConnectorSheet"]').click()
    sheet = page.locator("#voiceConnectorSheet")
    expect(sheet).to_be_visible()
    expect(sheet.locator("#voiceConnectorChip")).to_have_text("Off")
    master = sheet.locator("#voiceConnectorMaster .toggle")
    expect(master).to_have_attribute("aria-checked", "false")
    rows = sheet.locator("#voiceConnectorVendors [data-vendor]")
    expect(rows).to_have_count(4)
    for vid, label in _VENDORS:
        row = sheet.locator(f'[data-vendor="{vid}"]')
        expect(row).to_contain_text(label)
        expect(row).to_contain_text(f"/{vid}/mcp")
        expect(row.get_by_role("button", name=f"Copy the {label} address")).to_be_visible()
        assert stable_eval(row, _INSIDE) is True, f"{vid} row overflows the sheet"
    expect(sheet.locator('[data-vendor="claude"] .toggle')).to_have_attribute("aria-checked", "true")
    calls = sheet.locator("#voiceConnectorCalls li")
    expect(calls).to_have_count(2)
    expect(calls.nth(1)).to_contain_text("read_output")
    expect(calls.nth(1)).to_contain_text("1a2b3c4d")
    surface(page, "settings.voice-connector")

    master.click()
    expect(sheet.locator("#voiceConnectorChip")).to_have_text("On")
    expect(page.locator('[data-settings-value="voice-connector"]')).to_have_text("On")
    sheet.locator('[data-vendor="grok"] .toggle').click()
    expect(sheet.locator('[data-vendor="grok"] .toggle')).to_have_attribute("aria-checked", "true")
    master = sheet.locator("#voiceConnectorMaster .toggle")
    master.click()
    expect(sheet.locator("#voiceConnectorChip")).to_have_text("Off")
    assert posts == [{"target": "master", "on": True}, {"target": "grok", "on": True},
                     {"target": "master", "on": False}]

    # The Actions row: arm for 12 hours, then disarm.
    button = sheet.locator("#voiceConnectorArm")
    expect(sheet.locator("#voiceConnectorArmChip")).to_have_text("Not armed")
    expect(button).to_have_text("Arm for 12 hours")
    assert stable_eval(button, _INSIDE) is True, "the Arm button overflows the sheet"
    button.click()
    expect(sheet.locator("#voiceConnectorArmChip")).to_have_text("Armed")
    expect(sheet.locator("#voiceConnectorArmDetail")).to_contain_text("12 h left")
    expect(button).to_have_text("Disarm")
    button.click()
    expect(sheet.locator("#voiceConnectorArmChip")).to_have_text("Not armed")
    expect(button).to_have_text("Arm for 12 hours")
    assert posts[3:] == ["arm", "disarm"]


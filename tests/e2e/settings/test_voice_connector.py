"""Settings > Security > Voice connector: the master switch, one switch and
address per assistant, the setup fields and the recent calls; switching on and
off; arming and disarming the window in which it may act; editing a setting;
the Memory group's notes, added and deleted.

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


# Fictional setup values.
_SETTINGS = {"port": 8454, "access_team_domain": "example.cloudflareaccess.com",
                 "access_audience": "example-audience-tag", "owner_email": "owner@example.com",
                 "reply_timeout_s": 40, "log_retention_days": 30, "reply_hold_s": 3, "update_gap_s": 20}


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
        "settings": dict(_SETTINGS),
        "limits": {"port": {"min": 1024, "max": 65535}, "reply_timeout_s": {"min": 5, "max": 40},
                   "log_retention_days": {"min": 1, "max": 365},
                   "reply_hold_s": {"min": 1, "max": 15}, "update_gap_s": {"min": 5, "max": 120}},
    }


_INSIDE = """el => {
  const sheet = el.closest('.detail-card').getBoundingClientRect();
  const r = el.getBoundingClientRect();
  return r.width > 0 && r.left >= sheet.left - 1 && r.right <= sheet.right + 1;
}"""


def _move(current: dict, telegram: dict, target: str, on: bool) -> None:
    """What the switch route saves, into the mock's state."""
    if target == "telegram":
        telegram["enabled"] = on
    elif target.startswith("telegram:"):
        telegram["chats"][0]["on"] = on
    else:
        current["enabled" if target == "master" else target] = on


def test_voice_connector_switches_and_calls(authed_page: Page, base_url: str) -> None:
    page = authed_page
    current = {"enabled": False, "grok": False}
    window = {"armed": False, "seconds_left": 0, "armed_until": None}
    posts: list = []
    settings = dict(_SETTINGS)
    telegram: dict = {"enabled": False, "chats": []}

    def _read(route):
        _json(route, {**_state(current["enabled"], current["grok"]), "armed": dict(window),
                      "settings": dict(settings), "telegram": telegram})

    def _arm(route):
        arming = route.request.url.endswith("/arm")
        posts.append("arm" if arming else "disarm")
        window.update(armed=arming, seconds_left=12 * 3600 if arming else 0,
                      armed_until=1_900_000_000 if arming else None)
        _json(route, dict(window))

    def _switch(route):
        body = route.request.post_data_json
        posts.append(body)
        _move(current, telegram, body["target"], body["on"])
        _json(route, {"target": body["target"], "on": body["on"],
                      "confirmed": True if body["target"] == "master" else None, "problems": []})

    page.route(re.compile(r".*/api/voice-connector$"), _read)
    page.route(re.compile(r".*/api/voice-connector/switch$"), _switch)
    page.route(re.compile(r".*/api/voice-connector/(arm|disarm)$"), _arm)

    def _setting(route):
        body = route.request.post_data_json
        posts.append(body)
        settings[body["key"]] = body["value"]
        _json(route, {"key": body["key"], "value": body["value"], "problems": []})

    page.route(re.compile(r".*/api/voice-connector/settings$"), _setting)
    memory_posts = _route_memory(page)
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

    # The Armed row: on arms for 12 hours, off disarms, and a refused call
    # springs the switch back with a toast.
    armed = sheet.locator("#voiceConnectorArm .toggle")
    detail = sheet.locator("#voiceConnectorArmDetail")
    expect(armed).to_have_attribute("aria-checked", "false")
    assert stable_eval(armed, _INSIDE) is True, "the Armed switch overflows the sheet"
    armed.click()
    expect(armed).to_have_attribute("aria-checked", "true")
    expect(detail).to_contain_text("12 h left")
    armed.click()
    expect(armed).to_have_attribute("aria-checked", "false")
    expect(detail).to_contain_text("Reading only")
    refuse = re.compile(r".*/api/voice-connector/arm$")
    page.route(refuse, lambda route: route.fulfill(status=500, body="refused"))
    armed.click()
    expect(page.locator("#toast")).to_contain_text("Arm failed")
    expect(armed).to_have_attribute("aria-checked", "false")
    expect(armed).to_be_enabled()
    page.unroute(refuse)
    assert posts[3:] == ["arm", "disarm"]

    _check_setup(page, sheet, posts)
    _check_memory(sheet, memory_posts)
    _check_telegram(sheet, posts, telegram)


def _check_telegram(sheet, posts: list, telegram: dict) -> None:
    """Telegram: the empty line, then a chat's switch, disabled but keeping
    its choice while the master is off."""
    master = sheet.locator("#voiceConnectorTelegram .toggle")
    empty = sheet.locator("#voiceConnectorTelegramEmpty")
    expect(empty).to_be_visible()
    telegram["chats"].append({"id": "family", "name": "Family", "kind": "group", "on": False})
    before = len(posts)
    master.click()
    chat = sheet.locator('[data-telegram-chat="family"] .toggle')
    expect(chat).to_be_enabled()
    expect(empty).to_be_hidden()
    assert stable_eval(chat, _INSIDE) is True, "a chat's switch overflows the sheet"
    chat.click()
    expect(chat).to_have_attribute("aria-checked", "true")
    master.click()
    expect(chat).to_be_disabled()
    expect(chat).to_have_attribute("aria-checked", "true")
    assert posts[before:] == [{"target": "telegram", "on": True}, {"target": "telegram:family", "on": True},
                              {"target": "telegram", "on": False}]


def _check_setup(page: Page, sheet, posts: list) -> None:
    """Setup: every other config key is shown, and a field saves when left."""
    expect(sheet.locator("#voiceConnectorOwnerEmail")).to_have_value("owner@example.com")
    expect(sheet.locator("#voiceConnectorPort")).to_have_value("8454")
    expect(sheet.locator("#voiceConnectorCallsHint")).to_contain_text("for 30 days")
    timeout = sheet.locator("#voiceConnectorReplyTimeout")
    expect(timeout).to_have_value("40")
    expect(timeout).to_have_attribute("max", "40")
    timeout.fill("30")
    timeout.press("Tab")
    expect(page.locator("#toast")).to_contain_text("Wait for a reply (seconds) saved.")
    assert posts[5:] == [{"key": "reply_timeout_s", "value": 30}]
    expect(timeout).to_have_value("30")
    hold = sheet.locator("#voiceConnectorReplyHold")
    expect(hold).to_have_value("3")
    expect(hold).to_have_attribute("max", "15")
    expect(sheet.locator("#voiceConnectorUpdateGap")).to_have_value("20")
    hold.fill("5")
    hold.press("Tab")
    expect(page.locator("#toast")).to_contain_text("Report new steps after (seconds) saved.")
    assert posts[6:] == [{"key": "reply_hold_s", "value": 5}]




def _route_memory(page: Page) -> list:
    """Answer the Memory routes from one fictional long note; returns the
    POSTs they received."""
    notes = [{"id": "a1b2c3d4", "text": "chief means the fleet's chief session, " + "and nothing else " * 8,
              "created": 1}]
    posts: list = []

    def _memory(route):
        if route.request.method == "POST":
            body = route.request.post_data_json
            posts.append(body)
            notes.append({"id": "e5f6a7b8", "text": body["text"], "created": 2})
            _json(route, notes[-1])
            return
        _json(route, {"notes": list(notes), "max_notes": 50, "max_chars": 300})

    def _delete(route):
        body = route.request.post_data_json
        posts.append({"delete": body["id"]})
        gone = next(n for n in notes if n["id"] == body["id"])
        notes.remove(gone)
        _json(route, gone)

    page.route(re.compile(r".*/api/voice-connector/memory$"), _memory)
    page.route(re.compile(r".*/api/voice-connector/memory/delete$"), _delete)
    return posts


def _check_memory(sheet, posts: list) -> None:
    """Memory: the notes listed, a long one wrapped inside the sheet, one
    added and one deleted, each through its route."""
    rows = sheet.locator("#voiceConnectorMemory li")
    expect(rows).to_have_count(1)
    expect(rows.first).to_contain_text("1. chief means")
    assert stable_eval(rows.first, _INSIDE) is True, "a long note overflows the sheet"
    expect(sheet.locator("#voiceConnectorMemoryStatus")).to_have_text("1 of 50 notes.")
    sheet.locator("#voiceConnectorMemoryNew").fill("Answer in two sentences at most.")
    sheet.locator("#voiceConnectorMemoryAdd").click()
    expect(rows).to_have_count(2)
    expect(rows.nth(1)).to_contain_text("2. Answer in two sentences at most.")
    expect(sheet.locator("#voiceConnectorMemoryNew")).to_have_value("")
    sheet.get_by_role("button", name="Delete note 1").click()
    expect(rows).to_have_count(1)
    expect(rows.first).to_contain_text("1. Answer in two sentences")
    assert posts == [{"text": "Answer in two sentences at most."}, {"delete": "a1b2c3d4"}]

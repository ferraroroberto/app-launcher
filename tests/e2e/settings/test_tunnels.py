"""Settings > Security > Tunnels: each tunnel's live state, switching one on
through the auto-off choice, switching it off, and the logs.

Hermetic: every ``/api/security/tunnels`` route is answered by the mock, so no
app's switch file is written and no process list is read.
"""

from __future__ import annotations

import json
import re

import pytest
from playwright.sync_api import Page, expect

from tests.e2e._surface import surface
from tests.e2e.fixtures.ui import open_settings

pytestmark = [pytest.mark.smoke]

UNTIL = "2030-01-01T12:00:00+00:00"


def _json(route, body: dict) -> None:
    route.fulfill(status=200, content_type="application/json", body=json.dumps(body))


def _row(tid: str, name: str, state: str, *, always_on: bool = False) -> dict:
    return {"id": tid, "name": name, "hostname": f"{tid}.example.com", "always_on": always_on,
            "state": state, "since": None, "by": "tray boot (always on)" if always_on else None,
            "switched_on": state == "on" and not always_on, "until": UNTIL if state == "on" and not always_on else None,
            "pid": None}


def test_a_tunnel_switches_on_with_its_auto_off_then_off(authed_page: Page, base_url: str) -> None:
    page = authed_page
    states = {"app-launcher": "on", "photo-app": "off"}
    posts: list = []

    def _list(route):
        _json(route, {"process_list": "ok", "default_minutes": 120, "tunnels": [
            _row("app-launcher", "app-launcher", states["app-launcher"], always_on=True),
            _row("photo-app", "photo-app", states["photo-app"]),
        ]})

    def _log(route):
        _json(route, {"retention_days": 90, "events": [
            {"at": "2026-12-17T18:00:00+00:00", "tunnel": "photo-app", "event": "expired", "actor": "auto-off timer"},
        ]})

    def _switch(route):
        body = route.request.post_data_json
        posts.append(body)
        states["photo-app"] = "on" if body["on"] else "off"
        _json(route, {"id": "photo-app", "state": states["photo-app"], "confirmed": True,
                      "until": UNTIL if body["on"] else None})

    def _cloudflared(route):
        _json(route, {"found": True, "lines": ["INF Registered tunnel connection"]})

    page.route(re.compile(r".*/api/security/tunnels$"), _list)
    page.route(re.compile(r".*/api/security/tunnels/log$"), _log)
    page.route(re.compile(r".*/api/security/tunnels/photo-app$"), _switch)
    page.route(re.compile(r".*/api/security/tunnels/[^/]+/cloudflared-log$"), _cloudflared)
    page.goto(base_url, wait_until="domcontentloaded")
    open_settings(page)

    row_value = page.locator('[data-settings-value="tunnels"]')
    expect(row_value).to_have_text("All off")
    page.locator('[data-sheet="tunnelsSheet"]').click()
    sheet = page.locator("#tunnelsSheet")
    expect(sheet).to_be_visible()
    launcher = sheet.locator('[data-tunnel="app-launcher"]')
    photo = sheet.locator('[data-tunnel="photo-app"]')
    expect(launcher.locator(".chip")).to_have_text("Always on")
    expect(launcher.locator(".toggle")).to_have_count(0)
    expect(photo.locator(".chip")).to_have_text("Off")
    expect(sheet.locator("#tunnelsLog")).to_contain_text("photo-app auto-off")
    surface(page, "settings.tunnels")

    photo.locator(".toggle").click()
    on_sheet = page.locator("#tunnelOnSheet")
    expect(on_sheet).to_be_visible()
    expect(on_sheet.locator("#tunnelOnLead")).to_contain_text("photo-app.example.com")
    expect(on_sheet.locator('[data-minutes="120"]')).to_have_attribute("aria-pressed", "true")
    surface(page, "settings.tunnel-on")
    on_sheet.locator('[data-minutes="30"]').click()
    on_sheet.locator("#tunnelOnConfirm").click()
    expect(sheet).to_be_visible()
    expect(photo.locator(".chip")).to_have_text("On")
    expect(photo.locator(".toggle")).to_have_attribute("aria-checked", "true")
    assert posts == [{"on": True, "minutes": 30}]

    photo.locator(".toggle").click()
    expect(photo.locator(".chip")).to_have_text("Off")
    assert posts[-1] == {"on": False}

    photo.get_by_role("button", name="cloudflared log for photo-app").click()
    log_sheet = page.locator("#tunnelLogSheet")
    expect(log_sheet.locator("#tunnelLogText")).to_have_text("INF Registered tunnel connection")
    surface(page, "settings.tunnel-log")

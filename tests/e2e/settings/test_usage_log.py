"""The usage log in the real page (#1524): tabs and ``data-track`` controls
produce events, the page-hidden flush reaches the app's own endpoint with the
bearer token, and what it sends is only the contract (kind, ids, session id,
device class), to the app's own origin.

Hermetic: ``/api/usage/events`` is route-mocked so the run never writes to a
real usage log. The privacy rules themselves are pinned without a browser in
``tests/unit/usage/test_usage_log_adoption.py`` and ``tests/js/usage_log.test.mjs``; this
is the check that the wiring in ``main.js`` / ``tabs.js`` / ``index.html``
actually connects them.
"""

from __future__ import annotations

import json
import os
import re
from urllib.parse import urlparse

import pytest
from playwright.sync_api import Page, expect

from tests.e2e.fixtures.ui import close_settings, wait_view_wired
from tests.e2e.fixtures.waits import DEFAULT_TIMEOUT_MS, flush_requests, wait_until

pytestmark = pytest.mark.smoke

_USAGE = re.compile(r".*/api/usage/events$")
_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,63}$")
_ENVELOPE = {"session_id", "device_class", "os_class", "events"}


def test_views_and_taps_reach_the_own_origin_with_the_contract_only(
    authed_page: Page, base_url: str, auth_token: str,
) -> None:
    """Views and taps reach the app's own origin with the contract only; then,
    on the disposable instance, a newly tracked sheet and its controls reach
    the real summary."""
    page = authed_page
    posts: list[dict] = []
    foreign: list[str] = []
    origin = urlparse(base_url).netloc

    def record(route) -> None:
        req = route.request
        posts.append({"headers": req.headers, "body": json.loads(req.post_data or "{}")})
        route.fulfill(status=200, content_type="application/json",
                      body='{"accepted":0,"rejected":0}')

    page.route(_USAGE, record)
    page.on("request", lambda r: foreign.append(r.url)
            if r.method == "POST" and urlparse(r.url).netloc != origin else None)

    page.goto(f"{base_url}/", wait_until="domcontentloaded")
    page.locator("#tabApps").click()
    page.locator("#tabJobs").click()
    page.locator("#paneJobs .settings-open-btn").click()
    # The page goes hidden: the client flushes with a keepalive fetch carrying
    # the bearer header (a beacon cannot), and replaces nothing global.
    page.evaluate(
        "Object.defineProperty(document, 'visibilityState',"
        " { value: 'hidden', configurable: true });"
        " document.dispatchEvent(new Event('visibilitychange'));"
    )
    wait_until(page, lambda: any(
        e.get("kind") == "session_end" for p in posts for e in p["body"].get("events", [])
    ), "the page-hidden flush")
    flush_requests(page)

    events = [e for p in posts for e in p["body"]["events"]]
    seen = [(e["kind"], e.get("id"), e.get("view")) for e in events]
    assert ("view", "apps", None) in seen
    assert ("view", "jobs", None) in seen
    assert ("view", "settings", None) in seen
    assert ("tap", "settings-open", "jobs") in seen
    assert seen[-1][0] == "session_end"

    for p in posts:
        assert set(p["body"]) == _ENVELOPE
        assert p["body"]["device_class"] in {"phone", "tablet", "desktop"}
        if auth_token:
            assert p["headers"].get("authorization") == f"Bearer {auth_token}"
    for e in events:
        assert set(e) <= {"kind", "id", "view"}
        assert e["kind"] in {"session_start", "view", "tap", "session_end"}
        for field in ("id", "view"):
            if field in e:
                assert _ID.match(e[field]), e
    assert foreign == [], f"a POST left the app's own origin: {foreign}"
    for api in ("window.fetch", "navigator.sendBeacon"):
        assert page.evaluate(f"{api}.toString().includes('[native code]')"), f"{api} was wrapped"
    expect(page.locator("#paneSettings")).to_be_visible()

    # Unmocked from here, so it writes real rows: it runs only against the
    # disposable instance, never the live tray's log.
    if not os.environ.get("LAUNCHER_E2E_AUTOBOOT"):
        return
    page.unroute(_USAGE)
    _assert_a_tracked_sheet_and_its_controls_reach_the_summary(page, base_url, auth_token)


def _assert_a_tracked_sheet_and_its_controls_reach_the_summary(
    page: Page, base_url: str, auth_token: str,
) -> None:
    """A sheet's view and the taps inside it land in ``/api/usage/summary``."""
    # The server records a batch before it answers the POST, so a finished
    # POST carrying the tap is when the summary holds it. The client sends on
    # its own timer as well as on the hidden flush, so every POST from here on
    # counts, not only the flush's.
    landed: list[str] = []
    page.on("requestfinished", lambda r: landed.append(r.post_data or "")
            if _USAGE.match(r.url) else None)
    close_settings(page)
    wait_view_wired(page, "#paneJobs")
    page.locator('[data-track="jobs-filters"]').click()
    sheet = page.locator("#jobsSortSheet")
    expect(sheet).to_be_visible()
    sheet.locator('[data-track="jobs-sort.name"]').click()
    sheet.locator('[data-track="jobs-sort.done"]').click()
    expect(sheet).to_be_hidden()
    page.evaluate(
        "Object.defineProperty(document, 'visibilityState',"
        " { value: 'hidden', configurable: true });"
        " document.dispatchEvent(new Event('visibilitychange'));"
    )
    wait_until(page, lambda: any("jobs-sort.done" in body for body in landed),
               "the POST carrying the sheet taps to finish", timeout_ms=DEFAULT_TIMEOUT_MS)
    headers = {"Authorization": f"Bearer {auth_token}"} if auth_token else {}

    def summary(scope: str = "scripted") -> dict:
        return page.request.get(
            f"{base_url}/api/usage/summary?days=1&scope={scope}", headers=headers).json()

    report = summary()
    assert "jobs-sort.done" in report["controls"], report
    assert report["views"].get("sheet.jobs-sort", 0) >= 1
    assert report["controls"].get("jobs-sort.name", 0) >= 1
    # The harness's browser says it is automated, so none of this is yours.
    assert "jobs-sort.done" not in summary("you")["controls"]

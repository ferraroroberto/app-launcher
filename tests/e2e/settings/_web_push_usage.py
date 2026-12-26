"""The usage log's push outcomes, walked at the end of the Settings pane test: a
device switched off and on, and a page opened by the real service worker's
notification click.

The gate's webapp is not the installed launcher and a headless engine refuses
push, so the browser's push APIs and the /api/web-push routes are stubbed. The
notification click runs the served ``/push-sw.js`` itself against a fake scope.
"""

from __future__ import annotations

import json
import re

from playwright.sync_api import Page, Route, expect

from tests.e2e._surface import surface
from tests.e2e.fixtures.ui import open_settings
from tests.e2e.fixtures.usage_events import capture_taps
from tests.e2e.fixtures.waits import wait_until

_PREFS = {
    "kinds": {k: True for k in ("chief_question", "session_needs_you", "job_failed", "lane_merged")},
    "quiet": {"on": False, "start": "23:00", "end": "06:30"},
    "urgent": [],
}

# A secure page with a granted permission and one existing subscription, before the
# app's code runs: the gate serves plain HTTP, where the browser would hide the switches.
_PUSH_STUBS = """
(() => {
  const pin = (obj, name, value) => Object.defineProperty(obj, name, { configurable: true, get: () => value });
  pin(window, 'isSecureContext', true);
  pin(navigator, 'standalone', true);
  if (typeof Notification === 'undefined') window.Notification = function () {};
  pin(Notification, 'permission', 'granted');
  const endpoint = 'https://push.example.test/send/e2e';
  const make = () => ({ endpoint, toJSON: () => ({ endpoint }), unsubscribe: async () => { sub = null; return true; } });
  let sub = make();
  Notification.requestPermission = async () => 'granted';
  // Like a first-time browser: register() resolves while the worker is still
  // installing, and a subscribe before it is active fails.
  let activation = null;
  const reg = { active: null, pushManager: {
    getSubscription: async () => sub,
    subscribe: async () => {
      if (window.__pushRefused) throw new Error('refused by the test');
      if (!reg.active) throw new Error("Subscription failed - no active Service Worker");
      sub = make();
      return sub;
    },
  } };
  const register = async () => {
    activation = activation || new Promise((resolve) => setTimeout(() => { reg.active = {}; resolve(reg); }, 50));
    return reg;
  };
  window.__pushFreshWorker = () => { reg.active = null; activation = null; };
  const ready = { then: (ok, no) => (activation || new Promise(() => {})).then(ok, no) };
  pin(navigator, 'serviceWorker', { getRegistration: async () => reg, register, ready });
  if (!('PushManager' in window)) window.PushManager = function () {};
})();
"""

# Hands the served worker a push, taps the notification it showed, and returns
# the address it opened.
_TAP_NOTIFICATION = """async (payload) => {
  const source = await (await fetch('/push-sw.js')).text();
  const on = {}, shown = [], opened = [];
  let done;
  const waitUntil = (p) => { done = p; };
  new Function('self', source)({
    location: window.location,
    addEventListener: (name, fn) => { on[name] = fn; },
    registration: { showNotification: async (title, options) => { shown.push(options); } },
    clients: { matchAll: async () => [], openWindow: async (url) => { opened.push(url); } },
  });
  on.push({ data: { json: () => payload }, waitUntil });
  await done;
  on.notificationclick({ notification: { close() {}, data: shown[0].data }, waitUntil });
  await done;
  return opened[0];
}"""


def _json(route: Route, body: dict, status: int = 200) -> None:
    route.fulfill(status=status, content_type="application/json", body=json.dumps(body))


def _walk_urgent(page: Page) -> None:
    """Urgent switches show only while quiet hours are on; each tap saves the
    device's whole set, and a reload reads it back."""
    prefs = dict(_PREFS, quiet=dict(_PREFS["quiet"]))
    saved: list[dict] = []

    def save(route: Route) -> None:
        body = json.loads(route.request.post_data or "{}")
        saved.append(body)
        prefs["quiet"].update(body.get("quiet", {}))
        prefs["urgent"] = body.get("urgent", prefs["urgent"])
        _json(route, {"prefs": prefs})

    page.route(re.compile(r".*/api/web-push/device$"), lambda r: _json(r, {"subscribed": True, "prefs": prefs}))
    page.route(re.compile(r".*/api/web-push/prefs$"), save)
    rows = page.locator("[data-web-push-urgent] .toggle")
    quiet = page.locator("#webPushQuietToggle")
    # The first tap unlocks: it reads the saved switches.
    if quiet.get_attribute("aria-checked") == "mixed":
        quiet.click()
    expect(quiet).to_have_attribute("aria-checked", "false")
    expect(rows.first).to_be_hidden()
    quiet.click()
    expect(rows).to_have_count(4)
    expect(page.locator("[data-web-push-urgent]:visible")).to_have_count(4)
    expect(page.locator("[data-web-push-urgent] .toggle[aria-checked='true']")).to_have_count(0)

    chief = page.locator('[data-web-push-urgent="chief_question"] .toggle')
    failed = page.locator('[data-web-push-urgent="job_failed"] .toggle')
    chief.click()
    expect(chief).to_have_attribute("aria-checked", "true")
    assert saved[-1]["urgent"] == ["chief_question"]
    failed.click()
    expect(failed).to_have_attribute("aria-checked", "true")
    chief.click()
    expect(chief).to_have_attribute("aria-checked", "false")
    assert saved[-1]["urgent"] == ["job_failed"]

    page.reload(wait_until="domcontentloaded")
    open_settings(page)
    if quiet.get_attribute("aria-checked") == "mixed":
        quiet.click()
    expect(failed).to_have_attribute("aria-checked", "true")
    quiet.click()
    expect(page.locator("[data-web-push-urgent]:visible")).to_have_count(0)


def walk_push_usage(page: Page, base_url: str) -> None:
    """Only what the server confirmed is counted; a notification's address
    counts one open by kind and leaves no marker behind."""
    sent = capture_taps(page)
    answers = [500, 200]
    page.add_init_script(_PUSH_STUBS)
    page.route(re.compile(r".*/api/web-push$"), lambda r: _json(r, {"sends": True, "public_key": "stub"}))
    page.route(re.compile(r".*/api/web-push/device$"), lambda r: _json(r, {"subscribed": True, "prefs": _PREFS}))
    page.route(re.compile(r".*/api/web-push/unsubscribe$"), lambda r: _json(r, {"removed": True}))
    page.route(re.compile(r".*/api/web-push/subscribe$"),
               lambda r: _json(r, {"prefs": _PREFS}, answers.pop(0)))
    page.goto(base_url, wait_until="domcontentloaded")
    open_settings(page)

    device = page.locator("#webPushDeviceToggle")
    expect(device).to_have_attribute("aria-checked", "true")
    surface(page, "settings.notifications")
    device.click()
    expect(device).to_have_attribute("aria-checked", "false")
    assert sent("push.") == ["push.unsubscribed"]

    # A browser that refuses, then a server that fails: neither is counted.
    page.evaluate("window.__pushRefused = true")
    device.click()
    expect(page.locator(".toast", has_text="Notifications change failed")).to_be_visible()
    page.evaluate("window.__pushRefused = false; window.__pushFreshWorker()")
    device.click()
    wait_until(page, lambda: len(answers) == 1, "the failed subscribe")
    expect(device).to_have_attribute("aria-checked", "false")
    assert sent("push.") == ["push.unsubscribed"], "a refused or failed subscribe was counted"
    device.click()
    expect(device).to_have_attribute("aria-checked", "true")
    assert sent("push.") == ["push.unsubscribed", "push.subscribed"]
    _walk_urgent(page)

    opened = page.evaluate(_TAP_NOTIFICATION, {"url": "/?board=chief", "kind": "chief_question"})
    assert opened.endswith("/?board=chief&from=push&kind=chief_question"), opened
    page.goto(opened, wait_until="domcontentloaded")
    expect(page).to_have_url(base_url.rstrip("/") + "/")
    wait_until(page, lambda: len(sent("push.open")) > 0, "the push open event", interval_ms=100)
    page.reload(wait_until="domcontentloaded")
    expect(page.locator("nav.tabs .tab").first).to_be_visible()
    assert sent("push.open") == ["push.open.chief_question"]

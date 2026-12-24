"""The Packages card's browser check, run from the Sync all test's page (the same mocked Code tab).

The card lists each pinning repo; Sync packages opens the plan, one confirm starts the run, the
sheet counts it, closing the sheet leaves the count in the card's heading, and the end brings a
totals toast whose Report reopens the summary. Every endpoint is mocked with fictional repos.
"""

from __future__ import annotations

import json
import re

from playwright.sync_api import Page, expect

from tests.e2e import _fake_clock
from tests.e2e._surface import surface

_IDLE = {"done": 0, "total": 0, "current": None, "results": [], "error": None,
         "started_at": None, "finished_at": None}
_ROWS = [
    {"id": "alpha-site", "name": "alpha-site", "package": "fleet-ratchets", "pinned": "1.0.0", "latest": "1.1.0",
     "state": "behind", "part": "minor", "auto_merge": True, "settings_error": None, "source_error": None,
     "revert_to": None, "pr": {"state": "none"}},
    {"id": "beta-tools", "name": "beta-tools", "package": "fleet-ratchets", "pinned": "0.9.0", "latest": "1.1.0",
     "state": "behind", "part": "major", "auto_merge": False, "settings_error": None, "source_error": None,
     "revert_to": "0.8.0", "pr": {"state": "none"}},
    {"id": "gamma-lab", "name": "gamma-lab", "package": "fleet-ratchets", "pinned": "1.1.0", "latest": "1.1.0",
     "state": "current", "part": "", "auto_merge": False, "settings_error": None, "source_error": None,
     "revert_to": None, "pr": {"state": "none"}},
]
_RESULTS = [
    {"id": "alpha-site", "name": "alpha-site", "from": "1.0.0", "to": "1.1.0", "outcome": "merged",
     "reason": "merged and pushed to its origin; it is running (python) on the old version",
     "package": "fleet-helpers", "restart": "tray"},
    {"id": "beta-tools", "name": "beta-tools", "from": "0.9.0", "to": "1.1.0", "outcome": "failed",
     "reason": "the ratchets failed at: security ratchet: FAIL (security baseline)", "package": "fleet-ratchets",
     "checks": ["security ratchet: FAIL (security baseline)", "src/app.py:12 [secret]"],
     "fix_prompt": "Fix the gate on a package bump in beta-tools."},
    {"id": "delta-kit", "name": "delta-kit", "from": "1.0.0", "to": "1.1.0", "outcome": "failed",
     "reason": "the gate failed (exit 1)", "package": "fleet-ratchets", "checks": [], "fix_prompt": "Fix it."},
]


def check_package_sync(page: Page) -> None:
    running = {**_IDLE, "total": 2, "current": "alpha-site", "started_at": "s"}
    progress = {"now": running}

    def answer(body):
        return lambda route: route.fulfill(status=200, content_type="application/json", body=json.dumps(body))

    page.route(re.compile(r".*/api/package-sync(\?.*)?$"), answer({"packages": [], "repos": _ROWS, "run": _IDLE}))
    posted = []
    page.route("**/api/package-sync/run",
               lambda route: posted.append(route.request.post_data_json) or answer(running)(route))
    page.route("**/api/package-sync-progress", lambda route: route.fulfill(
        status=200, content_type="application/json", body=json.dumps(progress["now"])))

    card = page.locator("#packageSyncCard")
    card.locator("summary").click()
    expect(card.locator(".action-row-meta").first).to_contain_text("latest 1.1.0 · fleet-ratchets · merges itself · no bump PR")
    expect(card.locator(".action-row-meta").nth(1)).to_contain_text("needs your OK")
    # An up-to-date row has nothing to merge, so it says neither who merges nor that no PR waits.
    expect(card.locator(".action-row-meta").nth(2)).to_have_text("1.1.0 · latest 1.1.0 · fleet-ratchetsup to date")
    expect(card.locator("#packageSyncMeta")).to_have_text("2")
    expect(card.get_by_role("button", name="Revert to 0.8.0")).to_be_visible()

    card.locator("#packageSyncGo").click()
    sheet = page.locator("#packageSyncSheet")
    expect(sheet).to_be_visible()
    surface(page, "code.package-sync-run")
    expect(sheet.locator("#packageSyncSteps li").nth(1)).to_contain_text("a major: its gate runs, then it needs your OK")
    sheet.locator("#packageSyncConfirm").click()
    expect(sheet.locator("#packageSyncIntro")).to_contain_text("Syncing 1 of 2")
    expect(sheet.locator("#packageSyncConfirm")).to_be_disabled()

    # Closed, the run goes on and the card's heading counts it.
    sheet.locator(".detail-close").click()
    progress["now"] = {**running, "done": 1, "current": "beta-tools", "results": _RESULTS[:1]}
    _fake_clock.jump_interval(page, 1000, "package-sync-progress")
    expect(card.locator("#packageSyncMeta")).to_have_text("Syncing 2 of 2")

    # The end: a totals toast, and Report reopens the summary.
    progress["now"] = {**running, "done": 2, "current": None, "results": _RESULTS, "finished_at": "f"}
    _fake_clock.jump_interval(page, 1000, "package-sync-progress")
    expect(page.locator("#toast")).to_contain_text("Sync packages: failed 2 · merged 1")
    page.locator("#toast .toast-action").click()
    expect(sheet.locator('#packageSyncSummary li[data-step="failed"]')).to_contain_text("beta-tools")
    expect(sheet.locator('#packageSyncSteps li[data-step="failed"]').first).to_contain_text("security ratchet: FAIL")
    # A failed row folds its checks and hands the fix off; it stays sent once sent.
    failed = sheet.locator('#packageSyncSteps li[data-step="failed"]').filter(has_text="beta-tools")
    expect(sheet.locator('#packageSyncSteps li').filter(has_text="delta-kit")).to_contain_text("failure detail unknown")
    failed.locator("summary").click()
    expect(failed.locator("pre")).to_contain_text("src/app.py:12 [secret]")
    if page.context.browser.browser_type.name == "chromium":
        page.context.grant_permissions(["clipboard-read", "clipboard-write"])
    failed.get_by_role("button", name="Copy fix prompt").click()
    expect(page.locator("#toast")).to_contain_text("Fix prompt copied")
    page.route("**/api/package-sync/fix/beta-tools?package=fleet-ratchets", answer(
        {"repo": "beta-tools", "number": 7, "url": "u", "existed": False, "chief": "sent"}))
    failed.get_by_role("button", name="Send to chief").click()
    expect(failed.get_by_role("button", name="Sent beta-tools#7")).to_be_disabled()
    # Nothing restarts until asked: the offer opens a confirm, and only its action posts.
    restarts = []
    page.route("**/api/package-sync/restart/alpha-site?package=fleet-helpers",
               lambda route: restarts.append(route.request.url) or answer({"restarted": "alpha-site"})(route))
    sheet.get_by_role("button", name="Restart…").click()
    assert restarts == []
    page.get_by_role("button", name="Restart app", exact=True).click()
    expect(sheet.get_by_role("button", name="Restarted")).to_be_disabled()
    assert len(restarts) == 1

    sheet.locator("#packageSyncConfirm").click()
    expect(sheet).not_to_be_visible()

    # Update all: the same sheet says majors merge, and its one confirm sends that.
    assert posted == [{}]
    card.locator("#packageSyncAll").click()
    expect(sheet.locator("#packageSyncTitle")).to_have_text("Update all")
    expect(sheet.locator("#packageSyncSteps li").nth(1)).to_contain_text("a major: its gate runs, then it merges on a pass")
    progress["now"] = running
    sheet.get_by_role("button", name="Update all", exact=True).click()
    expect(sheet.locator("#packageSyncIntro")).to_contain_text("Syncing 1 of 2")
    assert posted == [{}, {"merge_all": True}]
    sheet.locator(".detail-close").click()

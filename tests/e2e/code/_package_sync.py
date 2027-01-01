"""The Packages card's browser check, run from the Sync all test's page (the same mocked Code tab).

The card lists each pinning repo; Update opens the plan, one confirm starts the run, the
sheet counts it, closing the sheet leaves the count in the card's heading, and the end brings a
totals toast whose Report reopens the summary. Every endpoint is mocked with fictional repos.
"""

from __future__ import annotations

import json
import re

from playwright.sync_api import Page, expect

from tests.e2e import _fake_clock
from tests.e2e._surface import surface
from tests.e2e.fixtures.waits import wait_until

_IDLE = {"done": 0, "total": 0, "current": None, "results": [], "error": None,
         "started_at": None, "finished_at": None}
def _behind(repo: str, package: str) -> dict:
    return {"id": repo, "name": repo, "package": package, "pinned": "1.0.0", "latest": "1.1.0", "state": "behind",
            "part": "minor", "settings_error": None, "source_error": None, "revert_to": None, "pr": {"state": "none"}}


# alpha-site pins both packages, gamma-lab is already current and epsilon-box is skipped by the run.
_ROWS = [
    _behind("alpha-site", "fleet-helpers"),
    {"id": "alpha-site", "name": "alpha-site", "package": "fleet-ratchets", "pinned": "1.0.0", "latest": "1.1.0",
     "state": "behind", "part": "minor", "settings_error": None, "source_error": None,
     "revert_to": None, "pr": {"state": "none"}},
    {"id": "beta-tools", "name": "beta-tools", "package": "fleet-ratchets", "pinned": "0.9.0", "latest": "1.1.0",
     "state": "behind", "part": "major", "settings_error": None, "source_error": None,
     "revert_to": "0.8.0", "pr": {"state": "none"}},
    _behind("delta-kit", "fleet-ratchets"),
    _behind("epsilon-box", "fleet-ratchets"),
    {"id": "gamma-lab", "name": "gamma-lab", "package": "fleet-ratchets", "pinned": "1.1.0", "latest": "1.1.0",
     "state": "current", "part": "", "settings_error": None, "source_error": None,
     "revert_to": None, "pr": {"state": "none"},
     # Pinned on the latest release, its app still on the one before: never "up to date".
     "live": {"state": "behind", "pin": "1.1.0", "installed": "1.0.0", "served": "abc1234", "running": True,
              "why": "1.0.0 is installed, 1.1.0 is pinned"}},
]
_ITEMS = [{"id": r["id"], "name": r["name"], "package": r["package"], "from": r["pinned"], "to": None} for r in _ROWS]


def _label(repo: str, package: str, before: str = "1.0.0") -> str:
    return f"{repo}\u00a0· {package}\u00a0· {before}\u00a0→\u00a01.1.0"


_PACKAGES = [{"name": name, "latest": "1.1.0", "error": None, "repos": 1}
             for name in ("fleet-helpers", "fleet-ratchets")]
_RESULTS = [
    {"id": "alpha-site", "name": "alpha-site", "from": "1.0.0", "to": "1.1.0", "outcome": "merged",
     "reason": "merged and pushed to its origin; it is running (python) on the old version",
     "package": "fleet-helpers", "restart": "tray"},
    {"id": "beta-tools", "name": "beta-tools", "from": "0.9.0", "to": "1.1.0", "outcome": "failed", "gate_failed": True,
     "reason": "the ratchets failed at: security ratchet: FAIL (security baseline)", "package": "fleet-ratchets",
     "checks": ["security ratchet: FAIL (security baseline)", "src/app.py:12 [secret]"],
     "fix_prompt": "Fix the gate on a package bump in beta-tools."},
    {"id": "gamma-lab", "name": "gamma-lab", "from": "1.1.0", "to": "1.1.0", "outcome": "current",
     "reason": "already on 1.1.0", "package": "fleet-ratchets"},
    {"id": "alpha-site", "name": "alpha-site", "from": "1.0.0", "to": "1.1.0", "outcome": "unknown",
     "reason": "the ratchets gave no result: timed out after 60 min (run twice)", "package": "fleet-ratchets", "checks": [],
     "branch": "package-sync/x",
     "next_step": "press Update again when the computer is quiet", "fix_prompt": "Settle it."},
    {"id": "epsilon-box", "name": "epsilon-box", "from": "1.0.0", "to": "1.1.0", "outcome": "skipped",
     "reason": "busy: a session in it is mid-turn", "package": "fleet-ratchets"},
    {"id": "delta-kit", "name": "delta-kit", "from": "1.0.0", "to": "1.1.0", "outcome": "failed",
     "reason": "the gate failed (exit 1)", "package": "fleet-ratchets", "checks": [], "fix_prompt": "Fix it."},
]


def _check_report(sheet) -> None:
    # One repo with both packages reads apart in the totals and in the rows.
    expect(sheet.locator('#packageSyncSummary li[data-step="unknown"]')).to_contain_text("alpha-site (fleet-ratchets 1.0.0 → 1.1.0)")
    expect(sheet.locator('#packageSyncSummary li[data-step="merged"]')).to_contain_text("alpha-site (fleet-helpers 1.0.0 → 1.1.0)")
    expect(sheet.locator("#packageSyncIntro")).to_have_text((
        "Done: 4 package moves in 3 repos. A move is one package in one repo, so a repo pinning both counts twice."))
    # What changed nothing is apart, each with its reason.
    expect(sheet.locator("#packageSyncSheetInHead")).to_have_text("In this update · 4 package moves")
    expect(sheet.locator("#packageSyncSheetIn > li")).to_have_count(4)
    expect(sheet.locator("#packageSyncSheetOutHead")).to_have_text("Not in this update · 2 repo rows")
    outside = sheet.locator("#packageSyncSheetOut > li")
    expect(outside.filter(has_text="gamma-lab")).to_contain_text("already on 1.1.0")
    expect(outside.filter(has_text="epsilon-box")).to_contain_text("busy: a session in it is mid-turn")
    unknown = sheet.locator('#packageSyncSheetIn > li[data-step="unknown"]')
    expect(unknown).to_contain_text("timed out after 60 min")
    expect(unknown).to_contain_text("Next: press Update again")
    expect(unknown.get_by_role("button", name="Copy fix prompt")).to_be_visible()
    expect(unknown.get_by_role("button", name="Send to chief")).to_be_enabled()


def _check_retry_skipped(page: Page, sheet, progress, running, answer) -> None:
    # The skipped pair is offered again; once nothing is skipped the same button closes the sheet.
    retried = []
    settled = {**progress["now"], "results": [r for r in _RESULTS if r["outcome"] != "skipped"]}
    page.route("**/api/package-sync/retry-skipped", lambda route: retried.append(1) or answer(running)(route))
    progress["now"] = settled
    sheet.get_by_role("button", name="Retry skipped (1)").click()
    expect(sheet.locator("#packageSyncConfirm")).to_have_text("Updating…")
    _fake_clock.jump_interval(page, 1000, "package-sync-progress")
    assert retried == [1]
    sheet.get_by_role("button", name="Close", exact=True).last.click()
    expect(sheet).not_to_be_visible()


def _check_refresh_toast(page: Page, card, answer) -> None:
    # The toast is up while the read is held, then says how it ended: failed, then what it found.
    held: list = []
    url = re.compile(r".*/api/package-sync\?refresh=1$")
    page.route(url, lambda route: held.append(route))
    toast = page.locator("#toast")
    button = card.locator("#packageSyncRefresh")
    for reply, said in (
        (lambda route: route.fulfill(status=500, content_type="application/json", body='{"detail": "no network"}'),
         "Refresh failed: no network"),
        (answer({"packages": _PACKAGES, "repos": _ROWS, "run": _IDLE}), "Refreshed: 1 not confirmed live, 5 behind"),
    ):
        button.click()
        expect(toast).to_have_text("Refreshing state…")
        expect(button).to_be_disabled()
        wait_until(page, lambda: bool(held), "the refresh read")
        reply(held.pop())
        expect(toast).to_have_text(said)
        expect(button).to_be_enabled()
    page.unroute(url)


def _check_one_row(page: Page, card) -> None:
    # One row's update asks once, then posts only its own pair; a refusal is said out loud.
    sent = []

    def refuse(route):
        sent.append(route.request.post_data_json)
        route.fulfill(status=409, content_type="application/json", body='{"detail": "an update is already running"}')

    page.route("**/api/package-sync/run", refuse)
    card.get_by_role("button", name="Update fleet-ratchets in beta-tools to 1.1.0").click()
    assert sent == []
    page.get_by_role("button", name="Update", exact=True).click()
    expect(page.locator("#toast")).to_contain_text("Update did not start: an update is already running")
    assert sent == [{"pairs": [{"id": "beta-tools", "package": "fleet-ratchets"}]}]
    # Only this mock: dropping every handler would send the full run to the server for real.
    page.unroute("**/api/package-sync/run", refuse)


def _check_closed_run(page: Page, card, sheet, progress, running) -> None:
    # Closed, the run goes on and the card's heading counts it.
    sheet.locator(".detail-close").click()
    # A skip leaves the update, so the count and its section drop together.
    skip = next(r for r in _RESULTS if r["outcome"] == "skipped")
    progress["now"] = {**running, "done": 2, "current": _label("beta-tools", "fleet-ratchets", "0.9.0"),
                       "results": [_RESULTS[0], skip]}
    _fake_clock.jump_interval(page, 1000, "package-sync-progress")
    expect(card.locator("#packageSyncMeta")).to_have_text("Updating 2 of 4 moves")
    expect(card.locator("#packageSyncList > li")).to_have_count(4)
    merged = card.locator("#packageSyncList > li").filter(has_text="fleet-helpers")
    expect(merged).to_contain_text("updated")
    expect(merged).not_to_contain_text("behind")
    skipped = card.locator("#packageSyncOut > li").filter(has_text="epsilon-box")
    expect(skipped).to_contain_text("skipped: busy")
    # Its reason wraps; cut to one line it would not say why.
    expect(skipped.locator(".action-row-meta-text")).to_have_css("white-space", "normal")
    # Another row's update is refused while this run goes on, never queued.
    card.get_by_role("button", name="Update fleet-ratchets in delta-kit to 1.1.0").click()
    expect(page.locator("#toast")).to_have_text("An update is already running; wait for it to finish")


def _check_offers(page: Page, sheet, answer) -> None:
    # A failed row folds its checks and hands the fix off; it stays sent once sent.
    failed = sheet.locator('#packageSyncSheetIn > li[data-step="failed"]').filter(has_text="beta-tools")
    expect(sheet.locator('#packageSyncSheetIn > li').filter(has_text="delta-kit")).to_contain_text("failure detail unknown")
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


def check_package_sync(page: Page) -> None:
    running = {**_IDLE, "total": 6, "current": _label("alpha-site", "fleet-helpers"), "started_at": "s",
               "step": "running its gate (verify-before-ship)", "step_at": "2026-01-01T00:00:00Z",
               "items": _ITEMS}
    progress = {"now": running}

    def answer(body):
        return lambda route: route.fulfill(status=200, content_type="application/json", body=json.dumps(body))

    page.route(re.compile(r".*/api/package-sync(\?.*)?$"), answer({"packages": _PACKAGES, "repos": _ROWS, "run": _IDLE}))
    posted = []
    page.route("**/api/package-sync/run",
               lambda route: posted.append(route.request.post_data_json) or answer(running)(route))
    page.route("**/api/package-sync-progress", lambda route: route.fulfill(
        status=200, content_type="application/json", body=json.dumps(progress["now"])))

    card = page.locator("#packageSyncCard")
    card.locator("summary").click()
    expect(card.locator(".action-row-meta").first).to_have_text("1.0.0 · fleet-helpersbehind: 1.0.0 to 1.1.0")
    expect(card.locator("#packageSyncOut .action-row-meta")).to_contain_text(
        "not live: 1.0.0 is installed, 1.1.0 is pinned, app serves abc1234")
    expect(card.locator("#packageSyncOut")).to_contain_text("installed 1.0.0, pinned 1.1.0")
    expect(card.locator("#packageSyncOut")).not_to_contain_text("up to date")
    expect(card.get_by_role("switch", name="Go live automatically")).to_have_attribute("aria-checked", "true")
    expect(card.locator("#packageSyncInHead")).to_have_text("In this update · 5 package moves")
    expect(card.locator("#packageSyncGo")).to_have_text("Update 5")
    expect(card.locator(".card-toolbar button")).to_have_count(2)
    expect(card.locator("#packageSyncMeta")).to_have_text("5")
    expect(card.get_by_role("button", name="Revert to 0.8.0")).to_be_visible()
    _check_refresh_toast(page, card, answer)
    _check_one_row(page, card)

    card.locator("#packageSyncGo").click()
    sheet = page.locator("#packageSyncSheet")
    expect(sheet).to_be_visible()
    surface(page, "code.package-sync-run")
    # Source lines read apart from repo rows, in their own section.
    expect(sheet.locator("#packageSyncSheetSources .package-sync-source")).to_have_count(2)
    expect(sheet.locator("li .package-sync-source")).to_have_count(0)
    expect(sheet.locator("#packageSyncSheetIn > li").nth(2)).to_contain_text("beta-tools · fleet-ratchets · 0.9.0 → 1.1.0")
    expect(sheet.locator("#packageSyncSheetOut > li")).to_contain_text("gamma-lab · fleet-ratchets · 1.1.0")
    sheet.locator("#packageSyncConfirm").click()
    expect(sheet.locator("#packageSyncIntro")).to_contain_text("Updating 1 of 5 package moves")
    expect(sheet.locator("#packageSyncSheetIn > li")).to_have_count(5)
    expect(sheet.locator("#packageSyncSheetIn > li").first).to_contain_text("alpha-site · fleet-helpers · 1.0.0 → 1.1.0")
    expect(sheet.locator("#packageSyncConfirm")).to_be_disabled()
    expect(sheet.locator("#packageSyncSheetIn > li").first).to_contain_text(
        re.compile(r"running its gate \(verify-before-ship\), \d"))

    _check_closed_run(page, card, sheet, progress, running)

    # The end: a totals toast, and Report reopens the summary.
    progress["now"] = {**running, "done": 2, "current": None, "results": _RESULTS, "finished_at": "f"}
    _fake_clock.jump_interval(page, 1000, "package-sync-progress")
    expect(page.locator("#toast")).to_contain_text("Update: failed 1 · gate failed 1 · skipped 1 · unknown 1 · up to date 1 · updated 1")
    page.locator("#toast .toast-action").click()
    expect(sheet.locator('#packageSyncSummary li[data-step="failed"]')).to_contain_text("beta-tools (fleet-ratchets 0.9.0 → 1.1.0)")
    _check_report(sheet)
    expect(sheet.locator('#packageSyncSheetIn > li[data-step="failed"]').first).to_contain_text("security ratchet: FAIL")
    _check_offers(page, sheet, answer)

    _check_retry_skipped(page, sheet, progress, running, answer)

    assert posted == [{}]
    # The card's own row carries the failed gate, its checks and the hand-off.
    row = card.locator("li.action-row").filter(has_text="beta-tools")
    expect(row).to_contain_text("gate failed")
    expect(row.locator("summary")).to_have_text("Failing checks")
    expect(row.get_by_role("button", name="Sent beta-tools#7")).to_be_disabled()

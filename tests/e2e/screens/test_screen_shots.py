"""The screenshot baseline's capture: the five tabs, Settings, a Life search with its Archived
group and its weaker match tiers, plus a sent HTML document's card and viewer, at phone and
desktop, light and dark.

`scripts/shot_baseline.py` compares what this writes under `tests/e2e/shots`
with the committed PNGs, so a move-only refactor proves it changed no pixel.
Every fetch that carries data, a clock or a build identity is route-mocked
with fictional values, so a shot never shows this machine's apps, jobs,
sessions or folders, and two runs of one commit write the same pixels.
Chromium only: unmarked tests are not run on WebKit/iPhone.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest
from playwright.sync_api import Browser, Page, expect

from tests.e2e._shot import PINNED_NOW, shot, variant_page, variants
from tests.e2e.fixtures.ui import (
    open_session_row,
    open_settings,
    open_settings_sheet,
    stub_session_mirror,
)
from tests.e2e.life_os._support import _pick_sort

pytestmark = pytest.mark.smoke

SHOTS_DIR = Path(__file__).resolve().parent.parent / "shots"
NOW = int(PINNED_NOW.timestamp())
STAMP = "2026-01-15T08:50:00Z"


def _job(job_id: str, name: str, **extra) -> dict:
    job = {
        "id": job_id, "name": name, "target_kind": "python", "schedule_chip": "daily 03:00",
        "next_run": "tomorrow 03:00", "next_run_epoch": NOW + 6 * 3600, "running": False,
        "stuck": False, "paused": False, "confirm": False, "params": [],
        "schedule": {"type": "daily", "at": "03:00"},
        "stats": {"last7": [{"run_id": f"h{i}", "status": "success", "outcome": "success"} for i in range(7)]},
    }
    return {**job, **extra}


def _app(app_id: str, name: str, kind: str, **extra) -> dict:
    return {"id": app_id, "name": name, "kind": kind, "bat_path": f"C:\\stub\\{app_id}\\run.bat",
            "added_at": "2026-01-01T00:00:00", "autostart": False, **extra}


def _skill(name: str) -> dict:
    return {"id": name, "name": name, "command": name, "description": "A fictional skill.", "skill_md": "x"}


#: A working session's CPU reading.
_LOAD = {"percent": 30, "hot": False, "cores_used": 2.4, "cores": 8, "memory_mb": 3277}
_SESSIONS = [
    {"session_id": f"s-{name}", "kind": "pty", "agent": "claude", "label": "", "project_dir": f"C:/stub/{name}",
     "name": name, "flags": "", "started_at": NOW - started, "alive": True, "rows": 40, "cols": 120,
     "live_title": "", "prompt_title": f"{name} title", "manual_title": "", "output_chars": 10,
     "board_column": column, "board_status": status, "load": _LOAD if status == "working" else None, "context_percent": context}
    for name, started, column, status, context in (
        ("alpha", 600, "claude_turn", "working", 22), ("beta", 3600, "your_turn", "awaiting-input", 41),
        ("gamma-with-a-title-long-enough-to-be-cut-on-a-phone", 7200, "claude_turn", "idle", 56))
]

_BOARD = {
    "generated_at": STAMP,
    "columns": {
        "backlog": [{"kind": "issue", "repo": "demo-project", "number": 12, "title": "A synthetic queued item",
                     "url": "https://example.invalid/12", "updated_at": STAMP, "labels": ["enhancement"]}],
        "claude_turn": [{"session_id": "s-alpha", "kind": "pty", "agent": "claude", "project_dir": "C:/stub/alpha",
                         "name": "alpha", "alive": True, "started_at": STAMP, "live_title": "a fictional task",
                         "prompt_title": "", "project": "alpha", "status": "working", "age_seconds": 240,
                         "summary": {"kind": "doing", "text": "Drafting the report, 3 of 5 sections.",
                                     "needs": None, "pr": None}}],
        "your_turn": [{"session_id": "s-beta", "kind": "pty", "agent": "claude", "project_dir": "C:/stub/beta",
                       "name": "beta", "alive": True, "started_at": STAMP, "live_title": "a fictional question",
                       "prompt_title": "", "project": "beta", "status": "awaiting-input", "age_seconds": 720,
                       "issue": "beta#66",
                       "summary": {"kind": "stopped", "text": "Needs an e2e suite or relaxed criteria.",
                                   "needs": "Your reply",
                                   "pr": {"number": 67, "url": "https://example.invalid/67"}}}],
        "other": [{"kind": "pr", "repo": "demo-project", "number": 15, "title": "A synthetic pull request",
                   "url": "https://example.invalid/15", "updated_at": STAMP, "is_draft": False}],
        "done": [{"kind": "issue", "repo": "demo-project", "number": 11, "title": "A synthetic finished item",
                  "url": "https://example.invalid/11", "updated_at": STAMP, "state": "closed", "labels": []}],
    },
    "github": {"fetched_at": STAMP, "error": None},
    "sessions_state": {"available": True, "stale": False, "updated_at": STAMP},
}

_SKILLS = {"available": True, "life_os_dir": "C:/stub/life", "skills": [_skill("garden-notes"), _skill("reading-list")]}
_APPS = {"scan_root": "C:\\stub", "apps": [
    _app("alpha-dash", "Alpha Dashboard", "streamlit"), _app("beta-web", "Beta Web", "webapp"),
    _app("gamma-tunnel", "Gamma Tunnel", "tunnel", tunnel_url="https://gamma.example.invalid/", health="up"),
    _app("omega-tray", "Omega Tray", "tray", autostart=True)]}


def _perf_entry(state: str, cold: float, trend: list, **extra) -> dict:
    over = state == "over-budget"
    return {
        "state": state, "run_id": "20260115T055000Z", "ts": "2026-01-15T05:50:00Z", "build": "0000000",
        "seeded": False,
        "cold_ready_ms": {"measured": cold, "budget": 2500, "status": "fail" if over else "pass"},
        "warm_ready_ms": {"measured": 640, "budget": 1500, "status": "pass"},
        "warm_bytes_kb": {"measured": 410, "budget": 800, "status": "pass"},
        "fails": ["cold.ready_ms"] if over else [], "trend": trend, "issues_url": None, **extra,
    }


#: Fictional perf-ledger answer: one app within budget, one over, the rest unmeasured.
_PERF = {"ledger": "ok", "rows": {"alpha-dash": "alpha", "beta-web": "beta"}, "apps": {
    "alpha": _perf_entry("pass", 1800, [2100, 1950, 2000, 1880, 1800]),
    "beta": _perf_entry("over-budget", 3100, [2200, 2400, 2600, 2900, 3100],
                        issues_url="https://example.invalid/beta/issues"),
}}

_JOBS = {"jobs": [
    _job("ledger", "Ledger reconciliation", alert_on_failure=True),
    _job("mailbox", "Mailbox sweep", schedule_chip="every 15 min", next_run_epoch=NOW + 300),
    _job("planner", "Planner sync", paused=True)]}

#: endpoint pattern -> body; every fetch the five tabs make that is not static.
_MOCKS = {
    # The host may be in a Remote Desktop session, which adds a Settings line.
    "/api/desktop-session": {"state": "local", "this_pc": True},
    r"/api/version": {"git_sha": "0000000", "built_at": "2026-01-15 08:00"},
    r"/api/system/load": {"level": "normal", "reason": None, "cores": 8, "top": [],
                          "cpu": {"state": "ok", "percent": 12, "owners": [
                              {"id": "lane", "percent": 6}, {"id": "job", "percent": 1},
                              {"id": "app", "percent": 3}, {"id": "other", "percent": 2},
                              {"id": "idle", "percent": 88}]},
                          "memory": {"used_bytes": 8 * 1024**3, "total_bytes": 32 * 1024**3, "percent": 25.0},
                          "age_seconds": 1.0,
                          "launcher": {"level": "ok", "why": None, "session_host": {"state": "ok"},
                                       "restart": {"state": "none"}, "doorbell": {"state": "off"}}},
    r"/api/system/health": {"verdict": "ok", "why": None, "reason": None, "fix": None},
    r"/api/rate-limits": {"quota_lines": []},
    r"/api/context-filter": {},
    r"/api/claude-code/sessions": {"sessions": _SESSIONS},
    r"/api/claude-code/sessions/s-alpha/context": {
        "percent": 22, "stale": False, "reason": None, "load": _LOAD},
    r"/api/claude-code/git-status": {"projects": []},
    r"/api/apps": _APPS,
    r"/api/apps/running": {"running": []},
    r"/api/apps/perf": _PERF,
    r"/api/ports/probe": {"listeners": []},
    r"/api/jobs": _JOBS,
    r"/api/jobs/agenda": {"days": 7, "generated_epoch": NOW, "occurrences": [
        {"job_id": "ledger", "name": "Ledger reconciliation", "fire_epoch": NOW + 6 * 3600,
         "cadence": "daily 03:00"}], "frequent": []},
    r"/api/skill-repo/skills": _SKILLS,
    r"/api/skill-repo/channels": {"profiles": [], "problems": [], "setup": {
        "file_present": True, "life_os_found": True, "bun": True, "plugin": True, "skills": []}},
    r"/api/skill-repo/recap-status": {"available": True, "ledger_exists": True, "age_days": 3.0,
                                   "staleness": "fresh", "proposal_pending": False, "proposal_name": None},
    r"/api/board": _BOARD,
    r"/api/board/chief-plan": {"state": "empty"},
    r"/api/board/next-to-start": {
        "state": "ok", "summary": "2 of 5 lanes · 3 free · held: CPU 100%, starts at 85% or below", "empty": "",
        "rows": [{"title": "A synthetic queued item", "repo": "demo-project", "number": 12,
                  "reason": "CPU busy, starts at 85% or below"}]},
    r"/api/board/github/refresh": {"fetched_at": STAMP, "error": None},
    r"/api/usage/events": {},
    r"/api/schema": {"databases": [{"id": "jobs", "label": "Job runs", "state": "ok", "tables": [], "links": []}]},
    r"/api/google/connection": {"connections": [{
        "id": "calendar", "label": "Google Calendar", "state": "connected", "account": "d***o@example.invalid",
        "scopes": ["calendar.events", "calendar.readonly"], "last_success": STAMP, "consent_command": ""}]},
    # Settings' "Screen time today" row: unmocked it counts the capture run's own
    # wall-clock minutes, so a run of a few minutes drifts the Settings shots.
    r"/api/usage/time": {"total_minutes": 0},
    # The build readout's restart sheet: answered, the readout gains its underline.
    r"/api/restart": {"targets": [{"id": "app", "label": "Restart app", "warning": ""}], "last": None},
    # The boot toast reads the launch checkout's git state, so a checkout behind its remote
    # would draw "Update available" over every shot.
    r"/api/restart/startup-check": {"state": "up-to-date", "target": "app"},
}

#: tab button -> the first row that proves the tab rendered its fixture.
_TABS = {
    "code": ("#tabClaude", "#sessionsList li"),
    "apps": ("#tabApps", "#appsList li.action-row"),
    "jobs": ("#tabJobs", "#jobsList li.job-row"),
    "life": ("#tabLifeOS", "#lifeOsList li.action-row"),
    "board": ("#tabBoard", "#boardColumns .board-card"),
}


def _json_route(body: dict):
    return lambda route: route.fulfill(status=200, content_type="application/json", body=json.dumps(body))


def _mock_data(page: Page) -> None:
    for pattern, body in _MOCKS.items():
        page.route(re.compile(rf".*{pattern}(\?.*)?$"), _json_route(body))


def _goto(page: Page, base_url: str) -> None:
    """Boot the page and wait for the build readout's restart wiring, which
    lands after first paint and would otherwise race the capture.

    The readout's dotted underline rasterises its dots a little differently
    from run to run (the glyphs above it do not move), so the capture draws
    it solid: still visibly tappable, and the same pixels every run.
    """
    page.goto(f"{base_url}/", wait_until="domcontentloaded")
    expect(page.locator("#buildReadout")).to_have_attribute("role", "button")
    page.add_style_tag(content=".page-foot-restart { text-decoration-style: solid; }")


_JOURNAL = {"state": "ok", "new_count": 3, "last_look": "2026-01-15T06:00:00Z", "entries": [
    {"ts": "2026-01-15T08:49:00Z", "kind": "merged", "ref": "demo-project#11", "actor": "autopilot",
     "text": "merged: a synthetic finished item", "ref_url": "https://example.invalid/11", "new": True},
    {"ts": "2026-01-15T08:45:00Z", "kind": "note", "ref": "", "actor": "autopilot",
     "text": "would: close out demo-project#12", "ref_url": "", "new": True},
    {"ts": "2026-01-15T08:30:00Z", "kind": "asked", "ref": "", "actor": "",
     "text": "waiting on a made-up answer", "ref_url": "", "new": True}]}


def _shoot_board_journal(page: Page, base_url: str, variant) -> None:
    """The Board again with the journal card holding an autopilot entry, a dry-run one and the chief's."""
    page.route(re.compile(r".*/api/board/chief-journal(\?.*)?$"), _json_route(_JOURNAL))
    _goto(page, base_url)
    page.locator("#tabBoard").click()
    expect(page.locator("#boardJournal .board-journal-row")).to_have_count(3)
    expect(page.locator("#boardJournal .board-journal-auto")).to_have_count(2)
    page.locator("#boardJournal").scroll_into_view_if_needed()
    shot(page, SHOTS_DIR / f"board-journal-{variant.slug}.png")


_PACKAGES = {
    "packages": [{"name": "fleet-ratchets", "latest": "1.2.0", "error": None}],
    "prs_read_at": STAMP,
    "repos": [
        {"id": "alpha-site", "name": "alpha-site", "package": "fleet-ratchets", "pinned": "1.1.0",
         "latest": "1.2.0", "state": "behind", "part": "minor", "settings_error": None,
         "pr": {"state": "open", "number": 41, "url": "https://example.invalid/41", "to": "1.2.0"}},
        {"id": "beta-tools", "name": "beta-tools", "package": "fleet-ratchets", "pinned": "1.2.0",
         "latest": "1.2.0", "state": "current", "part": "", "settings_error": None,
         "pr": {"state": "none"}},
        {"id": "gamma-lab", "name": "gamma-lab", "package": "fleet-ratchets", "pinned": "0.9.0",
         "latest": "1.2.0", "state": "behind", "part": "major", "settings_error": None,
         "pr": {"state": "unknown", "why": "no GitHub remote"}},
    ],
}


def _shoot_packages_card(page: Page, variant) -> None:
    """The Code tab's Packages card opened: a PR waiting, an unknown PR and an up-to-date repo."""
    page.route(re.compile(r".*/api/package-sync(\?.*)?$"), _json_route(_PACKAGES))
    card = page.locator("#packageSyncCard")
    card.locator("summary").click()
    expect(card.locator("li.action-row")).to_have_count(3)
    expect(card.locator("#packageSyncMeta")).to_have_text("2")
    expect(card.locator("li.action-row").nth(0)).to_contain_text("PR #41")
    expect(card.locator("li.action-row").nth(1)).to_contain_text("pull request unknown: no GitHub remote")
    card.evaluate("el => el.scrollIntoView()")
    shot(page, SHOTS_DIR / f"code-packages-{variant.slug}.png")


@pytest.mark.parametrize("name", _TABS)
def test_tab_shots(browser: Browser, base_url: str, name: str) -> None:
    tab, ready = _TABS[name]
    for variant in variants():
        with variant_page(browser, variant) as page:
            page.add_init_script(f"localStorage.setItem('app-launcher.theme', '{variant.theme}');")
            _mock_data(page)
            _goto(page, base_url)
            page.locator(tab).click()
            expect(page.locator(ready).first).to_be_visible()
            shot(page, SHOTS_DIR / f"{name}-{variant.slug}.png")
            if name == "board":
                _shoot_board_journal(page, base_url, variant)
            if name == "code":
                _shoot_packages_card(page, variant)


_REPORT_HTML = (
    "<!doctype html><html><head><style>"
    "body{font:15px/1.5 system-ui,sans-serif;margin:24px;color:#1f2328}"
    "h1{font-size:22px;margin:0 0 8px}table{border-collapse:collapse;margin-top:12px}"
    "td,th{border:1px solid #d1d9e0;padding:4px 10px;text-align:left}"
    "</style></head><body><h1>Garden plan</h1>"
    "<p>A fictional report: what grows where this season.</p>"
    "<table><tr><th>Bed</th><th>Crop</th></tr><tr><td>North</td><td>Beans</td></tr>"
    "<tr><td>South</td><td>Tomatoes</td></tr></table></body></html>"
)
_REPORT_ID = "0" * 31 + "1"
_CHAT = {
    "available": True, "source": "claude", "reason": None, "session_id": "s-alpha",
    "next_cursor": None, "tail": None, "size": 10,
    "entries": [
        {"kind": "user", "timestamp": STAMP, "offset": 0, "text": "Send me the garden plan.",
         "truncated": False, "sidechain": False},
        {"kind": "assistant", "timestamp": "2026-01-15T08:50:20Z", "offset": 5, "text": "Here it is.",
         "truncated": False, "sidechain": False},
    ],
    "outbox_rev": 1,
    "outbox": [{"id": _REPORT_ID, "name": "garden-plan.html", "caption": "", "kind": "html",
                "media": "text/html; charset=utf-8", "size": len(_REPORT_HTML),
                "timestamp": "2026-01-15T08:50:10Z"}],
}


def test_html_viewer_shots(browser: Browser, base_url: str) -> None:
    """A sent HTML document's card in the Chat pane, then its viewer open."""
    for variant in variants():
        with variant_page(browser, variant) as page:
            page.add_init_script(f"localStorage.setItem('app-launcher.theme', '{variant.theme}');")
            _mock_data(page)
            base = r".*/api/claude-code/sessions/s-alpha"
            page.route(re.compile(base + r"/transcript(\?.*)?$"), _json_route(_CHAT))
            page.route(re.compile(base + r"/outbox/[0-9a-f]+$"), lambda route: route.fulfill(
                status=200, content_type="text/html; charset=utf-8", body=_REPORT_HTML))
            stub_session_mirror(page)
            _goto(page, base_url)
            open_session_row(page, page.locator('#sessionsList li[data-session-id="s-alpha"]'), mode="chat")
            card = page.locator("#transcriptList .tr-file-card[data-kind='html']")
            expect(card.locator("iframe").content_frame.locator("h1")).to_have_text("Garden plan")
            shot(page, SHOTS_DIR / f"chat-html-{variant.slug}.png")
            card.locator(".tr-file-html-open").click()
            expect(page.locator("#htmlViewer iframe").content_frame.locator("h1")).to_have_text("Garden plan")
            shot(page, SHOTS_DIR / f"html-viewer-{variant.slug}.png")


_LIFE_HIT = {"skill": "garden-notes", "file": "2026-01-14-0900-seed-order.md",
             "path": ".claude/skills/garden-notes/conversations/2026-01-14-0900-seed-order.md",
             "date": "2026-01-14", "slug": "seed-order", "turns": 6, "sid": "", "agent": "claude",
             "topic": "ordering seeds for spring", "summary": "Picked three bean varieties.",
             "resumable": False, "live": "none", "pinned": False}
_ARCHIVED = {"archived": [
    {"day": "2026-01-12", "skill": "garden-notes", "capture": "2026-01-11-2100-seed-greeting.md",
     "title": "", "agent": "claude", "moved_at": "2026-01-12T04:00:00+01:00"}]}


def _tier_hit(day: str, slug: str, topic: str, match_tier: str) -> dict:
    file = f"2026-01-{day}-0900-{slug}.md"
    return {**_LIFE_HIT, "file": file, "path": f".claude/skills/garden-notes/conversations/{file}",
            "date": f"2026-01-{day}", "slug": slug, "topic": topic, "summary": "", "match_tier": match_tier}


#: The open conversation's turns, which the wide window's pane shows inline.
_LIFE_TRANSCRIPT = {"available": True, "agent": "claude", "truncated": False, "entries": [
    {"kind": "user", "text": "where do the bean canes go?", "offset": 0, "timestamp": None, "truncated": False},
    {"kind": "assistant", "text": "Two rows along the south fence, canes over netting.", "offset": 80,
     "timestamp": None, "truncated": False}]}

#: One skill's list with every status mark, a pinned row and a row that can't resume.
_LIFE_LIST = [
    {**_LIFE_HIT, "file": f"2026-01-{day}-0900-{slug}.md", "date": f"2026-01-{day}", "slug": slug,
     "path": f".claude/skills/garden-notes/conversations/2026-01-{day}-0900-{slug}.md",
     "topic": topic, "summary": summary, "live": live, "pinned": live == "none",
     "sid": f"00000000-0000-4000-8000-0000000000{day}", "resumable": True, "revision": "a" * 64}
    for day, slug, topic, summary, live in (
        ("14", "seed-order", "ordering seeds for spring", "Picked three bean varieties.", "none"),
        ("13", "bean-rows", "planting the bean rows", "Two rows, canes over netting.", "running"),
        ("12", "shed-beam", "painting the shed beam", "Primer first, then two coats.", "waiting"),
        ("11", "compost-bin", "turning the compost bin", "Two bays, not three.", "unknown"))]

_SEARCH_STATE = "skill-repo.convo-search"
#: query -> the hits it answers, in the server's rank order. The similar row is the newer one,
#: so a date sort has to move it above the exact row.
_TIER_HITS = {
    "seed": [_LIFE_HIT],
    "garden": _LIFE_LIST,
    "bean": [_tier_hit("08", "bean-rows", "planting the bean rows", "exact"),
             _tier_hit("13", "shed-beam", "painting the shed beam", "similar")],
    "tulips": [_tier_hit("09", "tool-shed", "tidying the tool shed", "closest"),
               _tier_hit("07", "compost-bin", "turning the compost bin", "closest")],
}


def _life_search_route(route) -> None:
    query = parse_qs(urlsplit(route.request.url).query)["q"][0]
    _json_route({"available": True, "query": query, "skill": "", "results": _TIER_HITS[query]})(route)


def _life_archived_route(route) -> None:
    query = parse_qs(urlsplit(route.request.url).query)["q"][0]
    _json_route(_ARCHIVED if query == "seed" else {"archived": []})(route)


def _shoot_life_tiers(page: Page, variant) -> None:
    """The similar and closest dividers in rank order; in a date order a chip on the row instead."""
    items = page.locator("#lifeOsConvoList > li")
    dividers = page.locator("#lifeOsConvoList .lifeos-convo-tier")
    page.locator("#lifeOsFilterInput").fill("bean")
    expect(dividers).to_have_text(["Did you mean"])
    expect(items).to_have_text([re.compile("bean rows"), "Did you mean", re.compile("shed beam")])
    shot(page, SHOTS_DIR / f"{_SEARCH_STATE}-similar-{variant.slug}.png")
    _pick_sort(page, "interaction")
    expect(dividers).to_have_count(0)
    expect(items).to_have_text([re.compile("shed beam.*Similar"), re.compile("bean rows")])
    expect(items.locator(".chip")).to_have_text(["Similar"])
    _pick_sort(page, "relevance")
    page.locator("#lifeOsFilterInput").fill("tulips")
    expect(dividers).to_have_text(["Nothing matched exactly — closest conversations"])
    expect(items).to_have_count(3)
    shot(page, SHOTS_DIR / f"{_SEARCH_STATE}-closest-{variant.slug}.png")


def test_life_search_shots(browser: Browser, base_url: str) -> None:
    """A Life search with the Archived group under its live hits, unfolded, its weaker tiers,
    then a list with every status mark, its menus and a conversation's sheet."""
    for variant in variants():
        with variant_page(browser, variant) as page:
            page.add_init_script(f"localStorage.setItem('app-launcher.theme', '{variant.theme}');")
            _mock_data(page)
            page.route(re.compile(r".*/api/skill-repo/conversations/search(\?.*)?$"), _life_search_route)
            page.route(re.compile(r".*/api/skill-repo/archived(\?.*)?$"), _life_archived_route)
            page.route(re.compile(r".*/conversations/model(\?.*)?$"),
                       _json_route({"agent": "claude", "model": "claude-sonnet-5-6"}))
            page.route(re.compile(r".*/api/skill-repo/file/transcript.*"), _json_route(_LIFE_TRANSCRIPT))
            _goto(page, base_url)
            page.locator("#tabLifeOS").click()
            page.locator("#lifeOsFilterInput").fill("seed")
            expect(page.locator("#lifeOsConvoList .lifeos-convo-row")).to_have_count(1)
            page.locator(".lifeos-archived-summary").click()
            expect(page.locator("#lifeOsArchivedList .lifeos-archived-row")).to_be_visible()
            shot(page, SHOTS_DIR / f"life-archived-{variant.slug}.png")
            _shoot_life_tiers(page, variant)
            _shoot_life_conversations(page, variant)


def _shoot_life_conversations(page: Page, variant) -> None:
    """A skill's conversations (marks, the Pinned group, the last-opened row), the row's menu,
    then a running conversation's sheet and that sheet's menu."""
    page.locator("#lifeOsFilterInput").fill("garden")
    rows = page.locator("#lifeOsConvoList .lifeos-convo-row")
    expect(rows).to_have_count(4)
    rows.nth(1).locator(".action-row-main").click()
    expect(page.locator("#lifeOsConvoSheetMeta")).to_contain_text("Claude Sonnet")
    if page.locator("#lifeOsPaneList").is_visible():
        expect(page.locator("#lifeOsPaneList .tr-turn")).to_have_count(2)
    shot(page, SHOTS_DIR / f"life-convo-sheet-{variant.slug}.png")
    page.locator("#lifeOsConvoSheetMenu").click()
    shot(page, SHOTS_DIR / f"life-convo-sheet-menu-{variant.slug}.png")
    page.keyboard.press("Escape")
    page.locator("#lifeOsConvoSheetClose").click()
    shot(page, SHOTS_DIR / f"life-conversations-{variant.slug}.png")
    rows.nth(2).locator(".action-row-kebab").click()
    shot(page, SHOTS_DIR / f"life-convo-menu-{variant.slug}.png")


def test_apps_perf_card_shots(browser: Browser, base_url: str) -> None:
    """The Apps tab's Performance card unfolded, the Running and Apps cards folded away above it."""
    for variant in variants():
        with variant_page(browser, variant) as page:
            page.add_init_script(f"localStorage.setItem('app-launcher.theme', '{variant.theme}');")
            _mock_data(page)
            _goto(page, base_url)
            page.locator("#tabApps").click()
            expect(page.locator("#appsList li.action-row").first).to_be_visible()
            page.locator(".apps-list-card summary").click()
            page.locator(".running-apps-card summary").click()
            page.locator(".apps-perf-card summary").click()
            expect(page.locator("#perfMeasured li.perf-row")).to_have_count(2)
            shot(page, SHOTS_DIR / f"apps-perf-{variant.slug}.png")


_CONFIG = {"projects_dir": "C:/stub/projects", "projects_ignore": [], "apps_scan_root": "C:/stub",
           "life_os_dir": "C:/stub/life", "fleet_config_dir": "C:/stub/fleet", "outbox_scratch_roots": [],
           "coding_hidden_agents": [], "coding_favorite_agent": "claude", "usage_providers": ["claude", "codex"],
           "hide_channel_sessions": True, "life_os_refresh_skill_instructions": True,
           "remote_power_guard": {"state": "off", "no_close": 0, "command_enable": "", "command_disable": ""}}


_VOICE_CONNECTOR = {
    "enabled": True, "state": "on", "problems": [], "calls_readable": True,
    "vendors": [{"id": vid, "label": label, "on": vid in ("claude", "grok"),
                 "url": f"https://voice.example.com/{vid}/mcp"}
                for vid, label in (("claude", "Claude"), ("grok", "Grok"), ("chatgpt", "ChatGPT"), ("gemini", "Gemini"))],
    "domains": [{"id": "home", "summary": "Home devices: a demo plug and the demo alarm.", "app": "demo-home",
                 "on": True},
                {"id": "tasks", "summary": "The demo task list.", "app": "demo-tasks", "on": False}],
    "calls": [{"time": STAMP, "vendor": "claude", "tool": "read_output", "verdict": "ok", "duration_ms": 84.0,
               "text_length": 0, "session": "1a2b3c4d"},
              {"time": STAMP, "vendor": "grok", "tool": "list_sessions", "verdict": "ok", "duration_ms": 41.0,
               "text_length": 0, "session": "-"}],
    "armed": {"armed": False, "seconds_left": 0, "armed_until": None},
    "settings": {"port": 8454, "access_team_domain": "example.cloudflareaccess.com",
                 "access_audience": "example-audience-tag", "owner_email": "owner@example.com",
                 "reply_timeout_s": 50, "log_retention_days": 30},
    "limits": {"port": {"min": 1024, "max": 65535}, "reply_timeout_s": {"min": 5, "max": 240},
               "log_retention_days": {"min": 1, "max": 365}},
}
# Two fictional standing notes in the Memory group.
_VOICE_MEMORY = {"notes": [{"id": "a1b2c3d4", "text": "chief means the fleet's chief session", "created": 1},
                           {"id": "e5f6a7b8", "text": "Answer in two sentences at most.", "created": 2}],
                 "max_notes": 50, "max_chars": 300}
# Armed with 11 h 20 min left, after a message sent by voice.
_VOICE_CONNECTOR_ARMED = {
    **_VOICE_CONNECTOR,
    "armed": {"armed": True, "seconds_left": 40800, "armed_until": 1_900_000_000},
    "calls": [{"time": STAMP, "vendor": "grok", "tool": "send_message", "action": "send_message",
               "verdict": "delivered", "duration_ms": 912.0, "text_length": 22, "session": "1a2b3c4d"},
              *_VOICE_CONNECTOR["calls"]],
}


def test_settings_shots(browser: Browser, base_url: str) -> None:
    """Settings scrolled to its Life OS groups: the skill-refresh switch on, Google
    Calendar connected and both of its switches off; then the Voice connector
    sheet, switched on, not armed and then armed."""
    for variant in variants():
        with variant_page(browser, variant) as page:
            page.add_init_script(f"localStorage.setItem('app-launcher.theme', '{variant.theme}');")
            _mock_data(page)
            page.route(re.compile(r".*/api/config$"), _json_route(_CONFIG))
            page.route(re.compile(r".*/api/fleet/scope$"), _json_route(
                {"available": True, "reason": None, "repos": [{"name": "demo-project", "status": "active"}]}))
            page.route(re.compile(r".*/api/desktop-session$"), _json_route(
                {"state": "local", "this_pc": True}))
            _goto(page, base_url)
            page.locator("#tabClaude").click()
            open_settings(page)
            toggle = page.locator("#lifeOsRefreshSkillToggle")
            expect(toggle).to_have_attribute("aria-checked", "true")
            expect(page.locator("#googleConnection .google-connection-row")).to_contain_text("Connected")
            toggle.evaluate("el => el.closest('.card').previousElementSibling.scrollIntoView()")
            shot(page, SHOTS_DIR / f"settings-{variant.slug}.png")
            # Settings › Security › Voice connector, switched on with two
            # assistants and two calls (state settings.voice-connector.not-armed).
            page.route(re.compile(r".*/api/voice-connector$"), _json_route(_VOICE_CONNECTOR))
            page.route(re.compile(r".*/api/voice-connector/memory$"), _json_route(_VOICE_MEMORY))
            page.locator('[data-sheet="voiceConnectorSheet"]').click()
            expect(page.locator("#voiceConnectorCalls li")).to_have_count(2)
            expect(page.locator("#voiceConnectorArm .toggle")).to_have_attribute("aria-checked", "false")
            shot(page, SHOTS_DIR / f"voice-connector-{variant.slug}.png")
            # The same sheet armed, with the time left (state
            # settings.voice-connector.armed).
            page.unroute(re.compile(r".*/api/voice-connector$"))
            page.route(re.compile(r".*/api/voice-connector$"), _json_route(_VOICE_CONNECTOR_ARMED))
            page.locator('#voiceConnectorSheet [data-sheet-close]').first.click()
            page.locator('[data-sheet="voiceConnectorSheet"]').click()
            expect(page.locator("#voiceConnectorArmDetail")).to_contain_text("11 h 20 min left")
            expect(page.locator("#voiceConnectorCalls li")).to_have_count(3)
            shot(page, SHOTS_DIR / f"voice-connector-armed-{variant.slug}.png")


_BOT_PROFILES = [
    {"id": "garden", "label": "Garden", "skill": "garden-notes", "relay": True, "resume_offer": True,
     "idle_close_minutes": 60, "model": "", "skill_found": True, "env_present": True, "running": True,
     "session_id": "s-garden", "restart_due": False, "restart_needed": True, "restart_fields": ["relay", "model"]},
    {"id": "reading", "label": "Reading", "skill": "reading-list", "relay": False, "resume_offer": True,
     "idle_close_minutes": 60, "model": "opus", "skill_found": True, "env_present": True, "running": False,
     "session_id": "", "restart_due": None, "restart_needed": None, "restart_fields": []},
]


def test_telegram_bot_shots(browser: Browser, base_url: str) -> None:
    """Settings › Telegram › one bot's sheet, with its restart banner showing."""
    for variant in variants():
        with variant_page(browser, variant) as page:
            page.add_init_script(f"localStorage.setItem('app-launcher.theme', '{variant.theme}');")
            _mock_data(page)
            page.route(re.compile(r".*/api/config$"), _json_route(
                {**_CONFIG, "channel_model": "sonnet"}))
            page.route(re.compile(r".*/api/skill-repo/channels$"), _json_route(
                {"profiles": _BOT_PROFILES, "problems": [], "setup": {
                    "file_present": True, "life_os_found": True, "bun": True, "plugin": True,
                    "skills": [{"id": "garden-notes", "name": "garden-notes"},
                               {"id": "reading-list", "name": "reading-list"}]}}))
            _goto(page, base_url)
            page.locator("#tabClaude").click()
            open_settings_sheet(page, "channelsSheet")
            page.locator('#channelBots [data-bot-id="garden"]').click()
            expect(page.locator("#botRestartBanner")).to_be_visible()
            shot(page, SHOTS_DIR / f"telegram-bot-{variant.slug}.png")

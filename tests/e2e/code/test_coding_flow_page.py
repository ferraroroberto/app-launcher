"""The Coding page (``/?page=coding``): reach, figures, an unknown source, and fit.

Hermetic: ``/api/coding-flow`` and ``/api/progress`` are answered from a store
built in this test with invented rows, so nothing reads GitHub or a lane file.
"""

from __future__ import annotations

import json
import re
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest
from playwright.sync_api import Page, expect

from src.progress.flow import report, store
from tests.e2e._surface import surface
from tests.e2e.code.test_progress_history import (
    _boot,
    _open_history,
    _payload,
    _Progress,
)
from tests.e2e.fixtures.ui import open_row_menu

pytestmark = pytest.mark.smoke

NOW = datetime(2026, 11, 4, 12, 0, tzinfo=timezone.utc)
RANGE = {"first": date(2026, 10, 6), "last": date(2026, 11, 4), "now": NOW, "tz": timezone.utc}


def _fill(path: Path) -> None:
    """Six issues, four with a lane; the gate file could not be read."""
    now = store.stamp(NOW)
    issues, lanes = [], []
    for n in range(1, 7):
        opened = NOW - timedelta(days=n, hours=6)
        closed = store.stamp(opened + timedelta(hours=5)) if n > 1 else None
        issues.append({
            "number": n, "title": f"Invented issue number {n} with a title long enough to wrap on a phone",
            "url": f"https://example.test/me/atlas-web/issues/{n}", "created_at": store.stamp(opened),
            "closed_at": closed, "reason": "NOT_PLANNED" if n == 2 else "COMPLETED" if closed else None,
            "pr": 100 + n if n > 2 else None, "merged_at": closed if n > 2 else None})
        if n > 2:
            lanes.append({"lane_key": str(n), "repo": "atlas-web", "issue": n, "agent": None, "model": None,
                          "started_at": store.stamp(opened + timedelta(hours=2)), "ended_at": closed,
                          "gate_reds": None, "steers": None})
    conn = store.connect(path)
    store.save_repo(conn, "atlas-web", {"issues": issues, "merges": [
        {"number": i["pr"], "merged_at": i["merged_at"]} for i in issues if i["pr"]]}, now)
    store.save_lanes(conn, store.LANE_LOG, lanes, now)
    store.save_lanes(conn, store.CHIEF_MAP, [], now)
    store.save_failure(conn, store.LANE_EVENTS, "lane-events.jsonl is not there", now)
    conn.close()


def _open(page: Page, base_url: str, tmp_path: Path) -> None:
    path = tmp_path / "flow.sqlite3"
    _fill(path)

    def answer(route) -> None:
        url = urlparse(route.request.url)
        query = {k: v[0] for k, v in parse_qs(url.query).items()}
        if url.path.endswith("/issues"):
            body = report.read_issues(path=path, outcome=query.get("outcome"), repo=query.get("repo"),
                                      offset=int(query["offset"]), limit=25, **RANGE)
        else:
            body = report.read(path=path, bucket=query["bucket"], **RANGE)
        route.fulfill(status=200, content_type="application/json", body=json.dumps(body))

    page.route(re.compile(r".*/api/coding-flow(/issues)?\?.*"), answer)
    _boot(page, base_url, _Progress(_payload(added=1200), _payload(added=1200)))


# Whatever the screen, a row of controls ends where the page does.
_ROWS = """sel => {
  const host = document.querySelector(sel).getBoundingClientRect();
  const rows = [];
  for (const part of document.querySelectorAll(sel + ' > :not([hidden])')) {
    const box = part.getBoundingClientRect();
    const row = rows.find(r => Math.abs(r.mid - (box.top + box.bottom) / 2) < 8);
    if (row) row.right = Math.max(row.right, box.right), row.left = Math.min(row.left, box.left), row.n += 1;
    else rows.push({mid: (box.top + box.bottom) / 2, left: box.left, right: box.right, n: 1});
  }
  return rows.map(r => [Math.round(r.left - host.left), Math.round(host.right - r.right), r.n]);
}"""


def _assert_controls_fill_their_rows(page: Page) -> None:
    wide = page.evaluate("matchMedia('(min-width: 1100px) and (pointer: fine)').matches")
    _view(page, "Issues")
    assert page.evaluate(_ROWS, "#flowViewIssues .flow-filters") == (
        [[0, 0, 2]] if page.viewport_size["width"] >= 640 else [[0, 0, 1], [0, 0, 1]])
    _view(page, "Flow")
    page.locator("#paneFlow").get_by_role("button", name="Custom", exact=True).click()
    expect(page.locator("#flowFrom")).to_be_visible()
    # Wide: the tabs, then range, From / To, grouping and Refresh on one line.
    assert page.evaluate(_ROWS, "#paneFlow > .flow-controls") == (
        [[0, 0, 1], [0, 0, 4]] if wide else [[0, 0, 1]] * 5)
    _view(page, "Issues")


def _view(page: Page, name: str) -> None:
    page.locator("#paneFlow").get_by_role("button", name=name, exact=True).click()


def test_output_matches_the_history_sheet_and_a_tab_leaves_the_page(page: Page, base_url: str, tmp_path: Path) -> None:
    _open(page, base_url, tmp_path)
    _open_history(page)
    expect(page.locator("#progressRepos tbody tr")).to_have_count(2)
    parts = ("progressTiles", "progressRepos", "progressAgents", "progressTokensLegend")
    sheet = [page.locator(f"#{part}").inner_text() for part in parts]
    page.locator("#progressSheetDone").click()

    page.locator("#codingUsageKebab").click()
    open_row_menu(page).get_by_role("menuitem", name="Coding page").click()
    flow = page.locator("#paneFlow")
    expect(flow).to_be_visible()
    expect(page.locator("#paneClaude")).to_be_hidden()
    expect(page).to_have_url(re.compile(r"\?page=coding$"))
    _view(page, "Output")
    expect(page.locator("#flow-progressRepos tbody tr")).to_have_count(2)
    assert [page.locator(f"#flow-{part}").inner_text() for part in parts] == sheet
    for chart in ("Loc", "Prs", "Issues", "Tokens"):
        expect(page.locator(f"#flow-progressChart{chart} svg")).to_be_visible()

    page.reload()
    expect(flow).to_be_visible()
    # Settings closes back onto the page, not onto a tab.
    flow.get_by_role("button", name="Settings").click()
    page.get_by_role("button", name="Close settings").click()
    expect(flow).to_be_visible()
    page.locator("#tabJobs").click()
    expect(flow).to_be_hidden()
    expect(page.locator("#paneJobs")).to_be_visible()
    expect(page).not_to_have_url(re.compile("page=coding"))


@pytest.mark.iphone
def test_views_name_an_unknown_source_and_fit_the_screen(page: Page, base_url: str, tmp_path: Path) -> None:
    _open(page, base_url, tmp_path)
    page.goto(f"{base_url}/?page=coding", wait_until="domcontentloaded")
    expect(page.locator("#flowProblem")).to_have_text("Gate runs: unknown")
    expect(page.locator("#flowGatesChart")).to_have_text("Gate runs unknown in this range")
    expect(page.locator('#flowTiles [data-tile="wait"]')).to_contain_text("2.0 h")
    expect(page.locator('#flowSources [data-source="lane_events"]')).to_contain_text("lane-events.jsonl is not there")
    # Only a source that is not whole wears a chip (#3544).
    expect(page.locator('#flowSources [data-source="lane_events"] .chip')).to_have_count(1)
    expect(page.locator('#flowSources [data-source="github"] .chip')).to_have_count(0)
    expect(page.locator('#flowSources [data-source="github"] .action-row-meta-tail')).to_contain_text("ago")
    surface(page, "code.flow-page")

    for theme in ("light", "dark"):
        page.evaluate("t => { document.documentElement.dataset.theme = t; }", theme)
        for name, landmark in (("Flow", "#flowOrderChart svg"), ("Rhythm", "#flowHeat"),
                               ("Output", "#flow-progressChartLoc svg"), ("Issues", "#flowIssues .flow-issue")):
            _view(page, name)
            expect(page.locator(landmark).first).to_be_visible()
            wide = page.evaluate("""() => Array.from(document.querySelectorAll('#paneFlow *')).filter(
                e => e.getBoundingClientRect().right > innerWidth + 1 && !e.closest('.progress-table-wrap, svg')
            ).map(e => e.className.toString())""")
            assert wide == [], (theme, name, wide)

    merged = page.locator('.flow-issue[data-ref="atlas-web#3"]')
    expect(merged).to_contain_text("Lane started2.0 h later")
    expect(merged).to_contain_text("Merged3.0 h later")
    expect(merged.get_by_role("link", name="PR #103")).to_have_attribute(
        "href", "https://example.test/me/atlas-web/pull/103")
    _assert_controls_fill_their_rows(page)

    page.locator("#flowOutcome").select_option("not_planned")
    expect(page.locator(".flow-issue")).to_have_count(1)
    expect(page.locator(".flow-issue")).to_contain_text("No lane recorded")

    # A slow grouping switch says it is running until its figures arrive.
    held: list = []
    page.route(re.compile(r".*/api/coding-flow\?.*bucket=week.*"), lambda route: held.append(route))
    page.locator("#paneFlow").get_by_role("button", name="Week", exact=True).click()
    loading = page.locator("#toast")
    expect(loading).to_contain_text("Loading data…")
    held[0].fallback()
    expect(loading).to_be_hidden()

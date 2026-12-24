"""A page header's exception parts open what they count (#3377): a lone item
itself, several the list that names them. Their hit areas never touch each
other's, the health light's or the CPU reading's at 390px."""
from __future__ import annotations

import copy
import re

import pytest
from playwright.sync_api import Page, expect

from tests.e2e._geometry import assert_min_target, assert_no_overlap
from tests.e2e.board._support import _board_payload, _mock_board, _mock_exchange, _plan
from tests.e2e.code.test_code_tab_glance import _STALLED, _WAITING, _WORKING, _mock
from tests.e2e.fixtures.waits import settled

pytestmark = pytest.mark.smoke


def _job(job_id: str, outcome: str, coverage: str = "ok") -> dict:
    return {"id": job_id, "name": job_id, "target_kind": "py", "schedule": {"type": "none"}, "params": [],
            "last_run": {"outcome": outcome}, "coverage": {"state": coverage}, "stats": {"last7": []}}


def _boot(page: Page, base_url: str, sessions: list, jobs: list) -> None:
    page.set_viewport_size({"width": 390, "height": 844})
    _mock_board(page)
    _mock_exchange(page)
    _mock(page, sessions)
    page.route(re.compile(r".*/api/jobs/[^/]+/runs.*"), lambda route: route.fulfill(json={"runs": []}))
    page.route(re.compile(r".*/api/jobs(\?.*)?$"), lambda route: route.fulfill(json={"jobs": jobs}))
    # A phone's scrollbar takes no width; desktop Chromium's takes 15px of the 390.
    page.add_init_script("addEventListener('DOMContentLoaded', () => "
                         "{ document.documentElement.style.scrollbarWidth = 'none'; })")
    page.goto(f"{base_url}/", wait_until="domcontentloaded")


def _assert_targets_are_apart(page: Page, pane: str, texts: list[str], full_size: bool = True) -> None:
    head = page.locator(f"{pane} > .home-head")
    parts = head.locator(".status > button.head-exception")
    expect(parts).to_have_text(texts)
    settled(page)
    targets = [parts.nth(i) for i in range(len(texts))]
    targets += [head.locator(sel) for sel in (".health-light", ".cpu-reading", ".theme-toggle-btn")]
    # Two-digit counts on both parts leave the light a little less than 44px wide.
    for target in targets if full_size else targets[:len(texts)]:
        assert_min_target(target)
    assert_no_overlap(targets)
    # What a finger hits, not only the boxes: every column of the row from the
    # last part to the reading's end belongs to one control, in order.
    hits = head.evaluate("""(head) => {
      const at = (x, y) => { const el = document.elementFromPoint(x, y); return el && el.closest('button'); };
      const box = (el) => el.getBoundingClientRect();
      const parts = [...head.querySelectorAll('.status > button')];
      const cpu = head.querySelector('.cpu-reading');
      const mid = (box(head).top + box(head).bottom) / 2;
      const order = [];
      for (let x = box(parts[0]).left; x < box(cpu).right; x += 1) {
        for (const y of [mid - 20, mid, mid + 20]) {
          const el = at(x, y);
          if (el && order[order.length - 1] !== el) order.push(el);
        }
      }
      const gap = parts[1] && at((box(parts[0]).right + box(parts[1]).left) / 2, mid);
      return { names: order.map((el) => el.className.split(' ')[0]), gap: !!gap };
    }""")
    assert hits == {"names": ["head-exception"] * len(texts) + ["health-light", "cpu-reading"], "gap": False}


@pytest.mark.iphone
def test_parts_have_their_own_44px_beside_the_cpu_reading(authed_page: Page, base_url: str) -> None:
    page = authed_page
    sessions = [_WAITING, _STALLED]
    _boot(page, base_url, sessions,
          [_job("a", "failed"), _job("b", "failed"), _job("c", "ok", "problem")])
    _assert_targets_are_apart(page, "#paneClaude", ["1 stalled", "1 you"])
    page.locator("#tabJobs").click()
    _assert_targets_are_apart(page, "#paneJobs", ["2 fail", "1 idle"])
    page.locator("#tabBoard").click()
    _assert_targets_are_apart(page, "#paneBoard", ["1 fail", "1 you"])

    sessions[:] = [{**s, "session_id": f"{s['session_id']}-{i}"} for s in (_WAITING, _STALLED) for i in range(12)]
    page.locator("#tabClaude").click()
    page.reload(wait_until="domcontentloaded")
    _assert_targets_are_apart(page, "#paneClaude", ["12 stalled", "12 you"], full_size=False)


def _assert_code_parts_land_on_the_card_or_the_lane(page: Page, base_url: str) -> None:
    sessions = [_WAITING]
    _boot(page, base_url, sessions, [])
    part = page.locator("#homeHeadStatus > button")
    expect(part).to_have_attribute("aria-label", "Open 1 needs you on the Board")
    part.click()
    expect(page.locator("#boardColumns li.board-item.expanded")).to_be_in_viewport()

    sessions.append({**_WAITING, "session_id": "s-wait-2"})
    page.locator("#tabClaude").click()
    page.reload(wait_until="domcontentloaded")
    expect(part).to_have_text("2 needs you")
    part.focus()
    page.keyboard.press("Enter")
    expect(page.locator("#boardColYours > summary")).to_be_in_viewport()
    expect(page.locator("#boardColYours")).to_have_attribute("open", "")

    # Nothing wrong: the plain count is text, not a control.
    sessions[:] = [_WORKING]
    page.locator("#tabClaude").click()
    page.reload(wait_until="domcontentloaded")
    expect(page.locator("#homeHeadStatus")).to_have_text("1 session")
    expect(part).to_have_count(0)


def _assert_jobs_parts_open_the_lone_run_or_the_narrowed_list(page: Page, base_url: str) -> None:
    _boot(page, base_url, [], [_job("a", "failed"), _job("b", "failed"), _job("c", "ok", "problem"), _job("d", "ok")])
    page.locator("#tabJobs").click()
    parts = page.locator("#jobsHeadStatus > button")
    rows = page.locator("#jobsList li.job-row")
    expect(rows).to_have_count(4)
    parts.first.click()
    expect(rows).to_have_count(2)
    expect(page.locator("#jobsFocusText")).to_have_text("Showing 2 jobs failing")
    page.locator("#jobsFocusClear").click()
    expect(rows).to_have_count(4)
    expect(page.locator("#jobsFocus")).to_be_hidden()

    parts.last.click()
    expect(page.locator("#jobSheet")).to_be_visible()
    expect(page.locator("#jobSheetTitle")).to_have_text("c")


def _assert_board_parts_open_the_job_the_lane_and_the_plan(page: Page, base_url: str, tmp_path) -> None:
    _boot(page, base_url, [], [_job("reporting", "failed")])
    page.locator("#tabBoard").click()
    parts = page.locator("#boardHeadStatus > button")
    parts.first.click()
    expect(page.locator("#jobSheetTitle")).to_have_text("reporting")
    page.keyboard.press("Escape")

    # Two failing: the lane that names both, though a project filter was on.
    payload = _board_payload()
    other = payload["columns"]["other"]
    other.append({**copy.deepcopy(other[-1]), "job_id": "second", "job_name": "second"})
    payload["columns"]["your_turn"] = []
    _mock_board(page, payload, _plan(tmp_path))
    page.locator("#tabBoard").click()
    expect(parts.first).to_have_attribute("aria-label", "Open 2 failing in PRs and jobs")
    page.locator("#boardDispatchRepo").evaluate("el => { el.value = 'app-launcher'; }")
    parts.first.click()
    expect(page.locator("#boardColOther li.board-item", has_text="second")).to_be_in_viewport()
    parts.last.click()
    expect(page.locator("#boardChiefPlan > summary")).to_be_in_viewport()


def _assert_apps_life_and_settings_parts_open_their_row_or_sheet(page: Page, base_url: str) -> None:
    apps = [{"id": f"app{i}", "name": f"App {i}", "kind": "webapp", "bat_path": ""} for i in range(20)]
    apps.append({"id": "tun", "name": "Tunnel Z", "kind": "tunnel", "bat_path": "", "health": "down"})
    page.route(re.compile(r".*/api/apps$"), lambda route: route.fulfill(json={"apps": apps}))
    page.route(re.compile(r".*/recap-status$"), lambda route: route.fulfill(
        json={"available": True, "staleness": "overdue", "days_since": 20}))
    page.route(re.compile(r".*/channels$"), lambda route: route.fulfill(status=503, json={}))
    _boot(page, base_url, [], [])

    page.locator("#tabApps").click()
    page.locator("#appsFilterInput").fill("App 1")
    page.locator("#appsHeadStatus > button").click()
    expect(page.locator("#appsList li[data-id='tun']")).to_be_in_viewport()

    page.locator("#tabLifeOS").click()
    page.locator("#lifeHeadStatus > button").click()
    expect(page.locator("#lifeOsRecap")).to_be_in_viewport()

    page.locator("#paneLifeOS > .home-head .settings-open-btn").click()
    telegram = page.locator("#settingsHeadStatus > button")
    assert_min_target(telegram)
    telegram.click()
    expect(page.locator("#channelsSheet")).to_be_visible()


@pytest.mark.iphone
def test_each_part_opens_what_it_counts(authed_page: Page, base_url: str, tmp_path) -> None:
    page = authed_page
    _assert_code_parts_land_on_the_card_or_the_lane(page, base_url)
    page.locator("#tabClaude").click()
    _assert_jobs_parts_open_the_lone_run_or_the_narrowed_list(page, base_url)
    _assert_board_parts_open_the_job_the_lane_and_the_plan(page, base_url, tmp_path)
    _assert_apps_life_and_settings_parts_open_their_row_or_sheet(page, base_url)

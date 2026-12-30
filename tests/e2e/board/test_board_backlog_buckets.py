"""Board e2e: the Backlog's one per-issue partition, and the plan card reading it.

The payload is the server classifier's own output (src/board/cards/backlog_buckets.py),
so the lane is proven against what the server sends, not a hand-written copy.
"""

from __future__ import annotations

import copy
import json
import re

import pytest
from playwright.sync_api import Page, expect

from src.board.cards import backlog_buckets
from src.chief.planning import plan as chief_plan
from tests.e2e.board._chief_support import _CHIEF_CARD
from tests.e2e.board._support import (
    _board_payload,
    _mock_board,
    _open_board,
    _route_board_from,
    _unfold,
)
from tests.e2e.fixtures.waits import stable_eval

pytestmark = [pytest.mark.smoke, pytest.mark.iphone]

LANE = "#boardColBacklog"


def _issue(number, title, labels=(), repo="app-launcher"):
    return {"kind": "issue", "repo": repo, "number": number, "title": title,
            "url": f"https://github.com/octo/{repo}/issues/{number}",
            "updated_at": "2026-07-01T10:00:00Z", "labels": list(labels)}


_PLAN_FILE = {
    "version": 1, "updated_at": "2026-07-01T10:00:00Z",
    "lanes": [{"repo": "app-launcher", "item": "#11", "status": "gate"}],
    "queue": [
        {"repo": "app-launcher", "ref": "#13", "title": "Next after the docs fix",
         "status": "queued", "after": "fleet-config#9"},
        {"repo": "app-launcher", "ref": "#16", "title": "Umbrella kept open",
         "status": "parked", "kind": "umbrella"},
        {"repo": "app-launcher", "ref": "#17", "title": "Waits on the docs fix",
         "status": "parked", "kind": "blocked-by", "blocked_by": "app-launcher#13"},
        {"repo": "app-launcher", "ref": "#18", "title": "Owner row without the label",
         "status": "parked", "kind": "owner"},
    ],
}


def _payload(tmp_path, plan_state="ok", more=()):
    issues = [
        _issue(11, "Lane holds this one"),
        _issue(12, "Shipped, needs a check", ["needs-validation"]),
        _issue(13, "Next after the docs fix"),
        _issue(14, "Nobody planned this"),
        _issue(15, "Nor this one"),
        _issue(16, "Umbrella kept open"),
        _issue(17, "Waits on the docs fix"),
        _issue(18, "Owner row without the label"),
        _issue(3, "Old idea in a resting repo", repo="sleepy"),
        *more,
    ]
    records = [_issue(90, "codebase-audit ledger", ["audit-meta"])]
    path = tmp_path / "chief-plan.json"
    path.write_text(json.dumps(_PLAN_FILE), encoding="utf-8")
    index = chief_plan.read_plan_index(path)
    if plan_state != "ok":
        index = {"state": plan_state, "lanes": [], "queue": [], "waiting": []}
    payload = _board_payload()
    health = backlog_buckets.classify(
        issues, records, index, markers_read=True, dormant_repos={"sleepy"})
    payload["columns"]["backlog"] = copy.deepcopy(issues + records)
    payload["backlog_buckets"] = health
    return payload, chief_plan.read_chief_plan(path, "octo")


def _headings(page: Page):
    return page.locator(f"{LANE} .board-bucket:not(.is-folded) > .board-bucket-fold > summary")


_STYLE_JS = ("el => { const s = getComputedStyle(el);"
             " return [s.fontSize, s.fontWeight, s.textTransform, s.letterSpacing].join('|'); }")


def _long_chip_gives_way(page: Page, chip) -> None:
    """A long reason gives way at phone width: the chip ends in its own ellipsis,
    and the repo, number and date beside it stay whole inside the row (LAYOUT-09)."""
    page.set_viewport_size({"width": 390, "height": 844})
    # Set and measured in one task, so a poll's re-render cannot land between.
    geo = stable_eval(chip, """chip => {
      chip.textContent = 'blocked by a-very-long-repository-name#12345';
      const el = chip.closest('li');
      const main = el.querySelector('.action-row-main').getBoundingClientRect();
      const text = el.querySelector('.action-row-meta-text');
      const stamp = el.querySelector('.board-card-stamp').getBoundingClientRect();
      return {mainRight: main.right, stampRight: stamp.right, stampShown: stamp.width > 0,
              textCut: text.scrollWidth > text.clientWidth,
              chipCut: chip.scrollWidth > chip.clientWidth,
              chipRight: chip.getBoundingClientRect().right};
    }""")
    assert geo["stampShown"] and geo["stampRight"] <= geo["mainRight"] + 1, geo
    assert geo["chipRight"] <= geo["mainRight"] + 1, geo
    assert not geo["textCut"], f"the repo and number are cut: {geo}"
    assert geo["chipCut"], f"the chip should be what ends in an ellipsis: {geo}"

    # A long repo name too: the text may now ellipsize, the date still stays whole.
    tight = stable_eval(chip, """chip => {
      const el = chip.closest('li');
      el.querySelector('.action-row-meta-text').textContent = 'other-app #497';
      const main = el.querySelector('.action-row-main').getBoundingClientRect();
      const stamp = el.querySelector('.board-card-stamp').getBoundingClientRect();
      return {mainRight: main.right, stampRight: stamp.right};
    }""")
    assert tight["stampRight"] <= tight["mainRight"] + 1, f"the date runs past the row: {tight}"


def test_backlog_buckets_count_fold_and_name_the_plan_groups(
    authed_page: Page, base_url: str, tmp_path
) -> None:
    """One page: every issue counts in one bucket, the plan card names the same
    buckets, every bucket folds on its own and every Board section heading is
    drawn at one size and style; then an unreadable plan is unknown, never
    "not planned"."""
    payload, plan = _payload(tmp_path)
    current = {"body": payload}
    _mock_board(authed_page, payload, plan=plan)
    _route_board_from(authed_page, current)
    _open_board(authed_page, base_url)

    # Same words and counts as the Backlog's Queued, Blocked and Umbrellas.
    plan_body = authed_page.locator("#boardChiefPlan .board-plan-body")
    expect(plan_body).to_have_attribute("data-state", "ok")
    expect(plan_body.locator(".board-plan-heading")).to_have_text(
        ["Lanes (1)", "Queued (1)", "Blocked (2)", "Umbrellas (1)"])

    # Folded, the lane says how much is in no plan instead of its count.
    expect(authed_page.locator(f"{LANE} .board-lane-exception")).to_have_text("2 not planned")
    _unfold(authed_page, "boardColBacklog")

    expect(_headings(authed_page)).to_have_text([
        "In progress (1)", "Waiting on you (1)", "Queued (1)", "Blocked (2)", "Not planned (2)"])
    # Every open issue counts, the folded buckets included; with nothing to
    # doubt about that total, no line sits above the buckets.
    expect(authed_page.locator(f"{LANE} .board-count")).to_have_text("10")
    expect(authed_page.locator(f"{LANE} .board-bucket-sum-line")).to_have_count(0)
    folds = authed_page.locator(f"{LANE} .board-bucket.is-folded summary")
    expect(folds).to_have_text(["Umbrellas (1)", "Records (1)", "Dormant (1)"])
    expect(authed_page.locator(f"{LANE} .board-bucket.is-folded .board-bucket-fold").first).not_to_have_attribute("open", "")

    def chips(bucket):
        return authed_page.locator(f"{LANE} .board-bucket[data-bucket='{bucket}'] .board-bucket-chip")
    expect(chips("in_progress")).to_have_text(["gate"])
    expect(chips("waiting")).to_have_text(["validate"])
    expect(chips("queued")).to_have_text(["after fleet-config#9"])
    expect(chips("blocked")).to_have_text(["blocked by app-launcher#13", "owner step · no label"])
    expect(chips("blocked").first).to_have_attribute("title", "blocked by app-launcher#13")

    _long_chip_gives_way(authed_page, chips("blocked").first)

    queued = authed_page.locator(f"{LANE} .board-bucket[data-bucket='queued'] details")
    blocked = authed_page.locator(f"{LANE} .board-bucket[data-bucket='blocked'] details")
    expect(queued).to_have_attribute("open", "")
    expect(queued.locator("ul > li").first).to_be_visible()
    queued.locator("summary").click()
    expect(queued).not_to_have_attribute("open", "")
    expect(queued.locator("ul > li").first).to_be_hidden()
    expect(queued.locator("summary")).to_have_text("Queued (1)")
    # Folding one bucket leaves the next alone.
    expect(blocked).to_have_attribute("open", "")
    queued.locator("summary").click()
    expect(queued).to_have_attribute("open", "")

    summaries = authed_page.locator(
        f"{LANE} .board-bucket-fold > summary, #boardChiefPlan .board-plan-fold-summary")
    expect(summaries).not_to_have_count(0)
    styles = {stable_eval(summary, _STYLE_JS) for summary in summaries.all()}
    assert len(styles) == 1, f"section headings differ in size or style: {styles}"
    assert styles.pop().startswith("16px|"), "section headings are the body size"

    # The plan turns unreadable: every issue is unknown, none "not planned".
    current["body"], _ = _payload(tmp_path, plan_state="unreadable")
    expect(authed_page.locator("#boardRefresh")).to_be_enabled()
    authed_page.locator("#boardRefresh").click()
    expect(_headings(authed_page)).to_have_text([
        "Unknown (9) · plan unreadable"])
    expect(authed_page.locator(f"{LANE} .board-lane-exception")).to_be_hidden()



def test_not_planned_issues_go_to_the_queue_in_the_order_picked(
    authed_page: Page, base_url: str, tmp_path
) -> None:
    """#3479: Select three Not planned issues and send them: one message names
    all three and the end, in the order picked. With no chief running the sheet
    says so and sends nothing."""
    payload, plan = _payload(tmp_path, more=[_issue(19, "Nor that one")])
    current = {"body": payload}
    _mock_board(authed_page, payload, plan=plan)
    _route_board_from(authed_page, current)
    sent: list = []

    def _answers(route):
        chief = route.request.post_data_json["chief"]
        sent.append(chief["head"])
        route.fulfill(json={"jobs": [{"key": chief["key"], "kind": "chief_send", "label": "chief",
                                      "state": "received"}]})

    authed_page.route(re.compile(r".*/api/board/answers$"), _answers)
    _open_board(authed_page, base_url)
    _unfold(authed_page, "boardColBacklog")
    bucket = authed_page.locator(f"{LANE} .board-bucket[data-bucket='not_planned']")
    dialog = authed_page.locator("#boardQueueDialog")
    send = dialog.locator("#boardQueueSend")

    # One row's menu, no chief: the sheet says why and Send stays off.
    bucket.locator(".board-issue-kebab").first.click()
    authed_page.locator('.row-menu [data-item="board-issue-queue"]').click()
    expect(dialog.locator("#boardQueueNote")).to_have_text("Chief not running.")
    expect(send).to_be_disabled()
    dialog.locator("#boardQueueClose").click()

    current["body"] = copy.deepcopy(payload)
    current["body"]["columns"]["claude_turn"].append(copy.deepcopy(_CHIEF_CARD))
    authed_page.locator("#boardRefresh").click()
    expect(authed_page.locator("#boardRefresh")).to_be_enabled()

    def check(number):
        return bucket.get_by_role("checkbox", name=re.compile(rf"#{number}:"))

    bucket.locator(".board-queue-select").click()
    # By keyboard and by a tap anywhere on the row; focus survives the pick.
    check(19).focus()
    authed_page.keyboard.press("Space")
    expect(check(19)).to_be_focused()
    bucket.locator("li", has_text="Nobody planned this").locator(".action-row-main").click()
    check(15).check()
    # A poll keeps the picked rows as drawn, so focus stays where it was.
    check(19).focus()
    authed_page.locator("#boardRefresh").dispatch_event("click")
    expect(authed_page.locator("#boardRefresh")).to_be_enabled()
    expect(check(19)).to_be_focused()
    size = stable_eval(bucket.locator(".board-queue-check").first,
                       "el => [el.offsetWidth, el.offsetHeight]")
    assert min(size) >= 44, size
    bucket.locator(".board-queue-send").click()
    expect(dialog.locator('.segmented-item[data-value="back"]')).to_have_attribute("aria-pressed", "true")
    send.click()
    expect(dialog).to_be_hidden()
    expect(bucket.get_by_role("checkbox")).to_have_count(0)

    bucket.locator(".board-queue-select").click()
    check(15).check()
    bucket.locator(".board-queue-all").click()
    bucket.locator(".board-queue-send").click()
    dialog.locator('.segmented-item[data-value="front"]').click()
    send.click()
    expect(dialog).to_be_hidden()

    assert sent == [
        "Queue from the Board (back): app-launcher#19, app-launcher#14, app-launcher#15",
        "Queue from the Board (front): app-launcher#15, app-launcher#14, app-launcher#19",
    ]

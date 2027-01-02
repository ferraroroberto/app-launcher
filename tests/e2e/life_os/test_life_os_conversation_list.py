"""Life OS tab e2e: the conversation rows' status, pins, kebab and swipes, and the one-line controls."""

from __future__ import annotations

import json as _json
import re

import pytest
from playwright.sync_api import Page, expect

from tests.e2e._geometry import assert_min_target, assert_no_overlap
from tests.e2e._surface import surface
from tests.e2e.fixtures.ui import life_launch_switch, open_row_menu
from tests.e2e.fixtures.waits import flush_requests, stable_eval, wait_until
from tests.e2e.life_os._support import (
    _FAKE_CONVERSATIONS,
    _below_the_split,
    _close_sheet,
    _convo_rows,
    _mock_search,
    _mock_skills,
    _open_conversations,
    _open_sheet,
    _pick_life_model,
)

pytestmark = pytest.mark.smoke


def _row(day: int, topic: str, **fields) -> dict:
    file = f"2026-03-{day:02d}-0900-c{day}.md"
    return {**_FAKE_CONVERSATIONS["conversations"][0], "file": file,
            "path": f".claude/skills/journal-daily/conversations/{file}",
            "date": f"2026-03-{day:02d}", "last_interaction": f"2026-03-{day:02d}",
            "topic": topic, "summary": f"{topic}, at some length, so that the line has to be cut short.",
            **fields}


def _rows() -> list:
    return [
        _row(9, "bean rows", live="running", live_sessions=["s-run"]),
        _row(8, "shed beam", live="waiting"),
        _row(7, "compost bin", live="none"),
        _row(6, "pruning plan", live="unknown"),
        _row(5, "seed order", live="none"),
    ]


def _serve(page: Page, rows: list) -> dict:
    """The list from ``rows`` (pins and stops written back into it) and every POST the page makes."""
    seen: dict = {"pins": [], "launches": [], "stops": [], "lists": 0}

    def _list(route):
        seen["lists"] += 1
        route.fulfill(status=200, content_type="application/json", body=_json.dumps(
            {"skill": "journal-daily", "available": True, "conversations": rows}))

    def _pin(route):
        body = _json.loads(route.request.post_data)
        seen["pins"].append(body)
        next(r for r in rows if r["file"] == body["file"])["pinned"] = body["pinned"]
        route.fulfill(status=200, content_type="application/json", body=_json.dumps({"ok": True, **body}))

    def _launch(route):
        seen["launches"].append(_json.loads(route.request.post_data))
        route.fulfill(status=200, content_type="application/json", body=_json.dumps({
            "conversation_action": "open", "model": "", "model_kept": None,
            "session": {"session_id": "s-live", "kind": "remote"}}))

    def _sessions(route):
        route.fulfill(status=200, content_type="application/json", body=_json.dumps({"sessions": [
            {"session_id": "s-run", "name": "bean chat", "kind": "remote", "alive": True}]}))

    def _stop(route):
        seen["stops"].append(route.request.url.rsplit("/", 2)[1])
        rows[0].update(live="none", live_sessions=[])
        route.fulfill(status=200, content_type="application/json", body=_json.dumps({"ok": True}))

    page.route(re.compile(r".*/api/claude-code/sessions$"), _sessions)
    page.route(re.compile(r".*/api/claude-code/sessions/[^/]+/stop$"), _stop)
    base = r".*/api/skill-repo/skills/journal-daily/conversations"
    _mock_skills(page)
    page.route(re.compile(base + "$"), _list)
    page.route(re.compile(base + "/pin$"), _pin)
    page.route(re.compile(base + "/launch$"), _launch)
    return seen


def _titles(page: Page):
    return page.locator("#lifeOsConvoList .action-row-title")


def _subheads(page: Page):
    return page.locator("#lifeOsConvoList .lifeos-convo-subhead")


@pytest.mark.iphone
def test_a_phones_rows_mark_fill_and_swipe_under_one_line_of_controls(
    authed_page: Page, base_url: str
) -> None:
    """One load of a list with every live state, then each leg below."""
    page = authed_page
    page.set_viewport_size({"width": 390, "height": 844})
    rows = _rows()
    rows[4].update(resumable=False, resume_reason="Capture is missing.")
    seen = _serve(page, rows)
    _mock_search(page, rows)
    _open_conversations(page, base_url)
    expect(_convo_rows(page)).to_have_count(5)
    _rows_mark_their_session_and_keep_the_opened_one_filled(page)
    _a_swipe_resumes_or_pins_and_a_mouse_never_does(page, seen)
    _the_controls_are_one_line(page)


def _rows_mark_their_session_and_keep_the_opened_one_filled(page: Page) -> None:
    """Each live state has its own named mark, "couldn't check" never passes for
    "no session", the meta stays one line, and the last-opened row keeps its fill."""
    rows = _convo_rows(page)
    for index, name in ((0, "Running"), (1, "Waiting for you"),
                        (3, "Couldn’t check for a running session")):
        expect(rows.nth(index).get_by_role("img", name=name)).to_be_visible()
    expect(rows.nth(2).locator(".action-row-status")).to_have_count(0)
    heights = stable_eval(page.locator("#lifeOsConvoList"),
                          "l => [...l.querySelectorAll('.action-row-meta')].map(m => m.offsetHeight)")
    assert max(heights) < 30, heights

    _open_sheet(page, 0)
    expect(page.locator("#lifeOsConvoSheetLive")).to_have_text("Running in a session now")
    _close_sheet(page)
    expect(page.locator("#lifeOsConvoList .is-selected .action-row-title")).to_have_text("bean rows")
    fill = page.evaluate(
        "() => { const p = document.createElement('i'); p.style.boxShadow = 'inset 0 0 0 100vmax var(--state-selected)';"
        " document.body.append(p); const c = getComputedStyle(p).boxShadow; p.remove(); return c; }")
    # The sliding surface is opaque, so the row's fill is its inset shadow.
    expect(rows.nth(0).locator(".action-row-swipe-surface")).to_have_css("box-shadow", fill)
    # Another one opened takes the fill; one with no session says nothing about one.
    _open_sheet(page, 2)
    expect(page.locator("#lifeOsConvoSheetLive")).to_be_hidden()
    _close_sheet(page)
    expect(page.locator("#lifeOsConvoList .is-selected .action-row-title")).to_have_text("compost bin")


def _resume_on_a_running_conversation_opens_its_session(page: Page, seen: dict) -> None:
    _open_sheet(page, 0)
    page.locator("#lifeOsConvoSheetResume").click()
    wait_until(page, lambda: len(seen["launches"]) == 1, "the resume POST")
    assert seen["launches"][0]["open_if_running"] is True, seen
    expect(page.locator("#toast")).to_contain_text("Opened bean rows: already running")
    expect(page.locator("#lifeOsConvoSheet")).to_be_hidden()


def test_a_pin_groups_its_row_and_a_running_one_resumes_into_its_session(
    authed_page: Page, base_url: str
) -> None:
    """Pin from the row's kebab: no refetch, a Pinned group over a rest that names
    its sort, there again after a reload and in a search; Unpin undoes it."""
    _below_the_split(authed_page)
    page = authed_page
    rows = _rows()
    seen = _serve(page, rows)
    _mock_search(page, rows)
    _open_conversations(page, base_url)
    expect(_subheads(page)).to_have_count(0)
    fetched = seen["lists"]
    last = _convo_rows(page).nth(4)
    last.locator(".action-row-kebab").click()
    surface(page, "lifeos.convo-menu")
    menu = open_row_menu(page)
    expect(menu.locator(".row-menu-label")).to_have_text([
        "Resume", "Pin to top", "Read the conversation", "Open raw", "Rename", "Copy link", "Delete"])
    expect(menu.locator(".row-menu-item").last).to_have_class(re.compile(r"\brow-menu-danger\b"))
    menu.locator("[data-item=lifeos-convo-pin]").click()
    pinned_first = ["seed order", "bean rows", "shed beam", "compost bin", "pruning plan"]
    expect(_titles(page)).to_have_text(pinned_first)
    expect(_subheads(page)).to_have_text(["Pinned", "Recent"])
    assert seen["pins"] == [{"file": "2026-03-05-0900-c5.md", "pinned": True}], seen
    assert seen["lists"] == fetched, "a pin refetched the list"

    _open_conversations(page, base_url)
    expect(_titles(page)).to_have_text(pinned_first)
    page.locator("#lifeOsConvoScope").click()
    page.locator("#lifeOsFilterInput").fill("garden")
    expect(_subheads(page)).to_have_text(["Pinned", "Relevance"])

    _convo_rows(page).first.locator(".action-row-kebab").click()
    unpin = open_row_menu(page).locator("[data-item=lifeos-convo-pin]")
    expect(unpin).to_have_text("Unpin")
    unpin.click()
    expect(_subheads(page)).to_have_count(0)
    _the_handoff_follows_the_toolbar_after_the_menu_was_built(page)
    _resume_on_a_running_conversation_opens_its_session(page, seen)
    _a_running_rows_kebab_stops_its_session(page, seen)


def _a_running_rows_kebab_stops_its_session(page: Page, seen: dict) -> None:
    """Stop leads the running row's kebab and the live mark clears in place; the
    sheet offers no model pick while it runs, and Resume is back afterwards."""
    model = page.locator(".lifeos-menu [data-item=lifeos-convo-model]")
    _open_sheet(page, 0)
    page.locator("#lifeOsConvoSheetMenu").click()
    expect(open_row_menu(page).locator("[data-item=lifeos-convo-pin]")).to_be_visible()
    expect(model).to_be_hidden()
    page.keyboard.press("Escape")
    _close_sheet(page)

    first = _convo_rows(page).first
    first.locator(".action-row-kebab").click()
    menu = open_row_menu(page)
    expect(menu.locator(".row-menu-label").first).to_have_text("Quit session")
    expect(menu.locator("[data-item=lifeos-convo-resume]")).to_have_count(0)
    menu.locator("[data-item=lifeos-convo-stop]").click()
    wait_until(page, lambda: seen["stops"] == ["s-run"], "the stop POST")
    expect(first.locator(".action-row-status")).to_have_count(0)
    first.locator(".action-row-kebab").click()
    expect(open_row_menu(page).locator(".row-menu-label").first).to_have_text("Resume")
    assert len(seen["launches"]) == 1, seen


def _the_handoff_follows_the_toolbar_after_the_menu_was_built(page: Page) -> None:
    _pick_life_model(page, "codex:gpt-6-luna")
    _convo_rows(page).first.locator(".action-row-kebab").click()
    handoff = open_row_menu(page).locator("[data-item=lifeos-convo-handoff]")
    expect(handoff).to_have_text("Continue in Codex")
    expect(handoff).to_have_attribute("data-sub", "New Codex chat, seeded with this one")
    page.keyboard.press("Escape")


# Synthetic pointer events, as the skill rows' swipe test drives them.
_SWIPE = """async ({ index, dx, type, rows = '#lifeOsConvoList .lifeos-convo-row' }) => {
  const li = document.querySelectorAll(rows)[index];
  const surface = li.querySelector('.action-row-swipe-surface');
  const r = surface.getBoundingClientRect();
  const x0 = r.left + r.width / 2, y0 = r.top + r.height / 2;
  const fire = (kind, x) => surface.dispatchEvent(new PointerEvent(kind, {
    pointerId: 7, pointerType: type, isPrimary: true, clientX: x, clientY: y0,
    bubbles: true, cancelable: true }));
  fire('pointerdown', x0);
  for (let i = 1; i <= 10; i++) {
    await new Promise((done) => setTimeout(done, 16));
    fire('pointermove', x0 + dx * i / 10);
  }
  const side = li.dataset.swipe || '';
  const label = side && li.querySelector('.action-row-swipe-pane[data-side=' + side + ']').textContent;
  fire('pointerup', x0 + dx);
  return { side, label, after: li.dataset.swipe || '' };
}"""


def _a_swipe_resumes_or_pins_and_a_mouse_never_does(page: Page, seen: dict) -> None:
    life_launch_switch(page, "#lifeOsDetached")

    def swipe(index: int, dx: int, kind: str = "touch") -> dict:
        return page.evaluate(_SWIPE, {"index": index, "dx": dx, "type": kind})

    assert swipe(0, 330, "mouse")["side"] == ""
    # Not running (here: waiting for the owner): the swipe still resumes.
    assert swipe(1, 330) == {"side": "leading", "label": "Resume", "after": ""}
    wait_until(page, lambda: len(seen["launches"]) == 1, "the swiped resume")
    assert swipe(1, -330)["label"] == "Pin"
    wait_until(page, lambda: len(seen["pins"]) == 1, "the swiped pin")
    expect(_titles(page).first).to_have_text("shed beam")
    assert swipe(0, -330)["label"] == "Unpin"
    wait_until(page, lambda: len(seen["pins"]) == 2, "the swiped unpin")
    expect(_subheads(page)).to_have_count(0)
    # One that can't resume rests open on its reason.
    assert swipe(4, 330) == {"side": "leading", "label": "Capture is missing.", "after": "leading"}
    flush_requests(page)
    assert len(seen["launches"]) == 1, seen
    # A running one stops instead, and its live mark clears without a reload.
    assert swipe(0, 330) == {"side": "leading", "label": "Quit", "after": ""}
    wait_until(page, lambda: seen["stops"] == ["s-run"], "the swiped stop")
    expect(_convo_rows(page).first.locator(".action-row-status")).to_have_count(0)
    assert len(seen["launches"]) == 1, seen


_CONTROLS = """bar => {
  const box = s => { const r = bar.querySelector(s).getBoundingClientRect();
                     return { l: r.left, r: r.right, y: r.top + r.height / 2, h: r.height }; };
  const look = s => { const c = getComputedStyle(bar.querySelector(s));
                      return [c.height, c.backgroundColor, c.borderTopColor, c.borderRadius].join('|'); };
  const hint = i => { const ctx = document.createElement('canvas').getContext('2d');
                      ctx.font = getComputedStyle(i).font;
                      return { painted: getComputedStyle(i, '::placeholder').color !== 'rgba(0, 0, 0, 0)',
                               need: ctx.measureText(i.placeholder).width, room: i.clientWidth }; };
  return { field: box('.lifeos-search'), sort: box('#lifeOsConvoSort'), model: box('#lifeOsModelBtn'),
           input: box('#lifeOsFilterInput'), chip: box('.lifeos-convo-scope .chip'),
           placeholder: hint(bar.querySelector('#lifeOsFilterInput')),
           looks: [look('#lifeOsConvoSort'), look('#lifeOsModelBtn')], bar: bar.getBoundingClientRect().right };
}"""


def _the_controls_are_one_line(page: Page) -> None:
    """One line at every width with both pills alike; a phone shortens the words
    and never squeezes the box away, even with a scope chip and typed text."""
    page.set_viewport_size({"width": 1920, "height": 844})
    bar = page.locator(".lifeos-controls")
    field = page.locator("#lifeOsFilterInput")
    word, agent = page.locator(".lifeos-pill-word"), page.locator(".lifeos-pill-agent")
    expect(field).to_have_attribute("placeholder", "Skills and conversations")
    expect(word).to_have_text("Recent")
    expect(word).to_be_visible()
    expect(agent).to_be_visible()

    for width, typed in ((1920, ""), (1440, ""), (1100, "bean"), (390, ""), (360, ""), (360, "bean")):
        page.set_viewport_size({"width": width, "height": 844})
        field.fill(typed)
        m = stable_eval(bar, _CONTROLS)
        assert m["field"]["r"] < m["sort"]["l"] and m["sort"]["r"] < m["model"]["l"], (width, m)
        assert max(abs(m[k]["y"] - m["field"]["y"]) for k in ("sort", "model")) <= 1, (width, m)
        assert m["model"]["r"] <= m["bar"] + 1, (width, m)
        assert m["looks"][0] == m["looks"][1] and m["sort"]["h"] == 36, (width, m)
        assert m["input"]["r"] - m["input"]["l"] >= 24, (width, typed, m)
        assert m["chip"]["r"] <= m["field"]["r"], (width, typed, m)
        # Beside the chip the placeholder is whole or absent, never cut.
        hint = m["placeholder"]
        assert typed or not hint["painted"] or hint["need"] <= hint["room"], (width, hint)
    expect(field).to_have_attribute("placeholder", "Search")
    expect(word).to_be_hidden()
    expect(agent).to_be_hidden()
    expect(page.locator("#lifeOsConvoSort")).to_have_attribute("aria-label", re.compile("^Sort: "))
    for control in ("#lifeOsConvoSort", "#lifeOsModelBtn", "#lifeOsFilterClear", "#lifeOsConvoScope"):
        assert_min_target(page.locator(control))
    assert_no_overlap([page.locator("#lifeOsConvoSort"), page.locator("#lifeOsModelBtn")])
    # Clear, then widen: with no list on screen the sort pill steps aside.
    page.locator("#lifeOsFilterClear").click()
    page.locator("#lifeOsConvoScope").click()
    expect(page.locator("#lifeOsConvoSort")).to_be_hidden()
    expect(page.locator("#lifeOsModelBtn")).to_be_visible()

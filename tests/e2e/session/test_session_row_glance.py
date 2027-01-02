"""The shared session row (issue #1433, step 1/7 of #1432), on both tabs.

The Code tab's session rows and the Board's session cards render one
anatomy of a one-line title and a one-line meta line, chips only for
exceptions. A Board card leads with the agent's avatar; a Code row (#3517)
shows no agent and is the Life conversation row, its two rings before the
kebab, swipe right to Stop and left to Copy link. "full control" is gone,
"detached" is a neutral chip, a stalled Board session carries a danger
"stalled" chip, and nothing draws a left-edge status border or dims an idle
card. A session carrying the shared
cross-tab title shows that same title on both tabs.

Hermetic: the session list and the Board payload are route-mocked before
``goto()`` (#510), with fictional sessions.
"""

from __future__ import annotations

import json as _json
import re
import time

import pytest
from playwright.sync_api import Page, expect

from tests.e2e.fixtures.ui import is_phone, open_session_row, stub_session_mirror
from tests.e2e.fixtures.waits import stable_eval, wait_until

pytestmark = pytest.mark.smoke

_NOW = int(time.time())
_SHARED_SID = "s-shared"
_SHARED_NAME = "Fixing the chunk merge bug"

_SESSIONS = [
    {"session_id": "s-chief", "kind": "pty", "agent": "claude", "label": "chief",
     "project_dir": "E:/sample/control-room", "name": "chief", "flags": "",
     "started_at": _NOW - 7200, "alive": True, "rows": 40, "cols": 120,
     "live_title": "", "prompt_title": "", "manual_title": "chief", "output_chars": 10},
    {"session_id": "s-pty", "kind": "pty", "agent": "claude", "label": "",
     "project_dir": "E:/sample/demo-garden", "name": "demo-garden", "flags": "",
     "started_at": _NOW - 600, "alive": True, "rows": 40, "cols": 120,
     "live_title": "",
     "prompt_title": "a deliberately long session title that cannot fit on one phone line",
     "manual_title": "", "output_chars": 10},
    {"session_id": "s-remote", "kind": "remote", "agent": "codex", "label": "",
     "project_dir": "E:/sample/a-rather-long-project-folder-name-for-the-meta-line",
     "name": "remote", "flags": "", "started_at": _NOW - 60, "alive": True,
     "live_title": "", "prompt_title": "detached worker", "manual_title": "",
     "output_chars": 0},
    # One live session carrying the shared cross-tab title (fleet-config#302),
    # on both tabs under the same id.
    {"session_id": _SHARED_SID, "kind": "pty", "agent": "claude", "label": "",
     "project_dir": "E:/sample/photo-lab", "name": "photo-lab", "flags": "",
     "started_at": _NOW - 300, "alive": True, "rows": 40, "cols": 120,
     "live_title": "", "prompt_title": "", "manual_title": "", "output_chars": 10,
     "shared_name": _SHARED_NAME, "shared_name_source": None},
]


def _card(sid: str, status: str, **extra) -> dict:
    card = {"session_id": sid, "kind": "pty", "agent": "claude", "alive": True,
            "project_dir": "E:/sample/demo-garden", "name": "demo-garden",
            "live_title": "", "prompt_title": sid + " title", "project": "demo-garden",
            "status": status, "age_seconds": 300, "started_at": "2026-09-10T11:00:00Z"}
    card.update(extra)
    return card


_BOARD = {
    "generated_at": "2026-09-10T12:00:00Z",
    "columns": {
        "backlog": [],
        "claude_turn": [
            _card("b-chief", "working", label="chief", name="chief", manual_title="chief"),
            _card("b-idle", "idle"),
            _card(_SHARED_SID, "working", project_dir="E:/sample/photo-lab", name="photo-lab",
                  project="photo-lab", prompt_title="", shared_name=_SHARED_NAME,
                  shared_name_source=None),
        ],
        "your_turn": [_card("b-stalled", "stalled"), _card("b-wait", "awaiting-input")],
        "other": [], "done": [],
    },
    "github": {"fetched_at": "2026-09-10T12:00:00Z", "error": None},
    "live_sessions": {"available": True, "error": None},
    "sessions_state": {"available": True, "stale": False, "updated_at": None},
    "active_issues": {"available": True, "updated_at": None, "count": 0},
}


def _mock(page: Page) -> None:
    def json_route(pattern: str, body: dict) -> None:
        page.route(re.compile(pattern), lambda route: route.fulfill(
            status=200, content_type="application/json", body=_json.dumps(body)))
    json_route(r".*/api/claude-code/sessions$", {"sessions": _SESSIONS})
    json_route(r".*/api/board(\?.*)?$", _BOARD)
    json_route(r".*/api/board/chief-plan$", {"state": "empty"})
    json_route(r".*/api/claude-code/git-status$", {"projects": []})
    json_route(r".*/api/board/github/refresh$", {"fetched_at": None, "error": None})
    json_route(r".*/api/rate-limits$", {"quota_lines": []})
    # The chief's Board card is part of what this measures; it is hidden by
    # default (a managed session), so the setting is switched off here.
    def config(route):
        resp = route.fetch()
        route.fulfill(response=resp, json={**resp.json(), "hide_channel_sessions": False})
    page.route(re.compile(r".*/api/config$"), config)


# One read per row (#1346): the row, its title and meta, and every chip, so a
# rebuild between reads can never mix two renders.
_ROW_GEOMETRY = """el => {
  if (!el.isConnected) return null;
  // Both tabs' rows are action-rows (#1502, #3517): the <li>, whose 60px
  // include the hairline above it.
  const tap = el;
  const r = tap.getBoundingClientRect();
  // The same anatomy on both tabs.
  const title = el.querySelector('.action-row-title');
  const meta = el.querySelector('.srow-meta, .action-row-meta');
  const line = (n) => parseFloat(getComputedStyle(n).lineHeight);
  const chips = Array.from(el.querySelectorAll('.srow-meta .chip, .action-row-meta .chip')).map(c => {
    const b = c.getBoundingClientRect();
    return {text: c.textContent, inside: b.right <= r.right + 0.5,
            whole: c.scrollWidth <= c.clientWidth + 0.5};
  });
  const style = getComputedStyle(tap);
  return {
    height: r.height,
    titleOneLine: title.getBoundingClientRect().height <= line(title) + 1,
    metaOneLine: meta.getBoundingClientRect().height <= line(meta) + 1,
    avatar: el.querySelector('.avatar') ? el.querySelector('.avatar').getBoundingClientRect().width : 0,
    chips,
    borderLeft: parseFloat(style.borderLeftWidth),
    opacity: parseFloat(style.opacity),
  };
}"""


def _assert_two_line_row(geom: dict, what: str, avatar: int) -> None:
    assert 60 <= geom["height"] <= 64, f"{what}: row is {geom['height']}px, not two lines"
    assert geom["titleOneLine"], f"{what}: title wraps"
    assert geom["metaOneLine"], f"{what}: meta wraps"
    assert geom["avatar"] == avatar, f"{what}: avatar is {geom['avatar']}px"
    assert geom["borderLeft"] == 0, f"{what}: left-edge status border is back"
    assert geom["opacity"] == 1, f"{what}: the card is dimmed"
    for c in geom["chips"]:
        assert c["inside"] and c["whole"], f"{what}: chip {c['text']!r} is cut"


# Whether the status words are drawn whole: on one line, with no box above them
# clipping. Overflow is read from scroll widths because WebKit reports the rects
# of ellipsized text already cut to the box.
_STATUS_WORDS = """el => {
  if (!el.isConnected) return null;
  const meta = el.querySelector('.board-card-meta');
  if (!meta || !meta.clientWidth) return null;
  const walk = document.createTreeWalker(meta, NodeFilter.SHOW_TEXT);
  let node;
  while ((node = walk.nextNode()) && !node.data.includes('waiting on task'));
  if (!node) return null;
  const range = document.createRange();
  const at = node.data.indexOf('waiting on task');
  range.setStart(node, at);
  range.setEnd(node, at + 'waiting on task'.length);
  let whole = range.getClientRects().length === 1;
  for (let box = node.parentElement; box !== meta.parentElement; box = box.parentElement) {
    const style = getComputedStyle(box);
    if (style.display === 'contents' || style.overflowX === 'visible') continue;
    whole = whole && box.scrollWidth <= box.clientWidth;
  }
  const lines = meta.getBoundingClientRect().height
    / parseFloat(getComputedStyle(meta).lineHeight);
  return {whole, lines: Math.round(lines)};
}"""


def _assert_status_word_whole_beside_a_long_repo_name(
    authed_page: Page, base_url: str
) -> None:
    """At 390px a long repo name never cuts the Board row's status word."""
    authed_page.set_viewport_size({"width": 390, "height": 844})
    repos = {
        "b-short": "demo",
        # Fits a line alone, not beside the status words.
        "b-long": "a-rather-long-sample-repository-name",
        # Longer than a line: the name is what gets cut.
        "b-over": "a-rather-long-sample-repository-name-that-outruns-a-phone-line",
    }
    board = {**_BOARD, "columns": {**_BOARD["columns"], "your_turn": [], "claude_turn": [
        _card(sid, "waiting-on-task", project=repo, model="Sonnet")
        for sid, repo in repos.items()
    ]}}
    authed_page.route(re.compile(r".*/api/board(\?.*)?$"), lambda route: route.fulfill(
        status=200, content_type="application/json", body=_json.dumps(board)))
    authed_page.goto(f"{base_url}/", wait_until="domcontentloaded")
    authed_page.locator("#tabBoard").click()

    for sid, repo in repos.items():
        row = authed_page.locator(f'#boardColumns li.board-item[data-session-id="{sid}"]')
        expect(row.locator(".board-card-meta .action-row-meta-text")).to_have_text(
            f"{repo} · waiting on task")
        expect(row.locator(".board-meta-repo")).to_have_attribute("title", repo)
        got = stable_eval(row, _STATUS_WORDS)
        assert got["whole"] is True, (sid, got)
        assert got["lines"] == (1 if sid == "b-short" else 2), (sid, got)


@pytest.mark.iphone
def test_code_rows_and_board_cards_share_the_session_row(
    authed_page: Page, base_url: str
) -> None:
    _mock(authed_page)
    authed_page.goto(f"{base_url}/", wait_until="domcontentloaded")

    # -- Code tab --
    def row(sid: str):
        return authed_page.locator(f'#sessionsList li[data-session-id="{sid}"]')

    expect(row("s-pty")).to_be_visible(timeout=10_000)
    expect(authed_page.locator("#sessionsList")).not_to_contain_text("full control")
    # No avatar and no agent anywhere on a Code row (#3517).
    expect(authed_page.locator("#sessionsList :is(.avatar, .agent-icon)")).to_have_count(0)
    # The normal case gets no chip; a detached row says so, neutrally.
    expect(row("s-pty").locator(".chip")).to_have_count(0)
    detached = row("s-remote").locator(".chip.session-detached")
    expect(detached).to_have_text("detached")
    expect(detached).to_have_attribute("data-tone", "neutral")
    # Meta is the folder, then the uptime as a tail figure, on Code.
    expect(row("s-pty").locator(".srow-meta-text")).to_have_text("demo-garden")
    expect(row("s-pty").locator(".action-row-meta-tail")).to_have_text(
        re.compile(r"^up \d+m"))
    for sid in ("s-chief", "s-pty", "s-remote"):
        _assert_two_line_row(stable_eval(row(sid), _ROW_GEOMETRY), sid, 0)
    # Both tabs call the same sessionTitle(), so the shared title is the one
    # name the Code row and the Board card show for that session.
    expect(row(_SHARED_SID).locator(".name")).to_have_text(_SHARED_NAME)

    # -- Board --
    authed_page.locator("#tabBoard").click()

    def card(sid: str):
        return authed_page.locator(f'#boardColumns li.board-item[data-session-id="{sid}"]')

    expect(card("b-stalled")).to_be_visible(timeout=10_000)
    stalled = card("b-stalled").locator(".chip.board-stalled-chip")
    expect(stalled).to_have_text("stalled")
    expect(stalled).to_have_attribute("data-tone", "danger")
    # Status is plain meta, the age its tail figure: "repo · status", "age";
    # stalled says it once, as the chip.
    expect(card("b-wait").locator(".board-card-meta .action-row-meta-text")).to_have_text(
        "demo-garden · needs you")
    expect(card("b-wait").locator(".board-card-meta .action-row-meta-tail").first).to_have_text("5m")
    expect(card("b-stalled").locator(".board-card-meta .action-row-meta-text")).to_have_text(
        "demo-garden")
    expect(card("b-stalled").locator(".board-card-meta .action-row-meta-tail").first).to_have_text(
        "5m")
    # With no exception to say a board card has no chip; where it runs is a plain word.
    expect(card("b-wait").locator(".chip")).to_have_count(0)
    expect(card("b-wait").locator(".board-model-chip")).to_have_count(1)
    expect(card("b-idle").locator('.avatar-badge[data-badge="alive"]')).to_have_count(1)
    expect(card("b-chief").locator('.avatar-badge[data-badge="crown"]')).to_have_count(1)
    for sid in ("b-chief", "b-idle", "b-stalled", "b-wait"):
        _assert_two_line_row(stable_eval(card(sid), _ROW_GEOMETRY), sid, 36)
    expect(card(_SHARED_SID).locator(".board-card-title")).to_have_text(_SHARED_NAME)
    # The brand mark is a sprite <svg>, so its accessible name is aria-label.
    expect(card(_SHARED_SID).locator(".board-agent-icon")).to_have_attribute(
        "aria-label", "Claude Code")

    # Tap behaviour is unchanged: the card still toggles its drawer.
    card("b-wait").locator("button.board-card").click()
    expect(card("b-wait").locator(".board-drawer")).to_be_visible()

    authed_page.locator("#tabClaude").click()
    _check_marks_swipes_and_hover(authed_page, base_url)
    _check_cpu_figures(authed_page, base_url)
    _assert_status_word_whole_beside_a_long_repo_name(authed_page, base_url)


# Each row's status, and its first ring: the CPU share while it works, else the
# icon of its state.
_MARKS = [
    ("m-work", {"board_status": "working"}, "cpu"),
    ("m-wait", {"board_status": "awaiting-input"}, "waiting"),
    ("m-done", {"board_status": "idle-finished"}, "finished"),
    ("m-idle", {"board_status": "idle"}, "idle"),
    ("m-remote", {"board_status": "working", "kind": "remote"}, "cpu"),
    ("m-unread", {"board_status": None}, "unknown"),
]

# Synthetic touch pointer events through the real handlers (swipe.js);
# Playwright's touch emulation only taps.
_SWIPE = """async (el, dx) => {
  const surface = el.querySelector('.action-row-swipe-surface');
  const r = surface.getBoundingClientRect();
  const x0 = r.left + r.width / 2;
  const y = r.top + r.height / 2;
  const fire = (kind, x) => surface.dispatchEvent(new PointerEvent(kind, {
    pointerId: 7, pointerType: 'touch', isPrimary: true,
    clientX: x, clientY: y, bubbles: true, cancelable: true,
  }));
  fire('pointerdown', x0);
  for (let i = 1; i <= 8; i++) {
    await new Promise((done) => setTimeout(done, 16));
    fire('pointermove', x0 + dx * i / 8);
  }
  fire('pointerup', x0 + dx);
}"""


def _check_marks_swipes_and_hover(authed_page: Page, base_url: str) -> None:
    """The Code rows' marks, swipes and hover, on a second session list."""
    authed_page.set_viewport_size({"width": 390, "height": 844})
    sessions = [
        {**_SESSIONS[1], "session_id": sid, "name": sid, "prompt_title": sid,
         "board_column": "claude_turn", **extra}
        for sid, extra, _ in _MARKS
    ]
    authed_page.route(re.compile(r".*/api/claude-code/sessions$"), lambda route: route.fulfill(
        status=200, content_type="application/json", body=_json.dumps({"sessions": sessions})))
    stops: list = []
    authed_page.route(re.compile(r".*/api/claude-code/sessions/[^/]+/stop$"), lambda route: (
        stops.append(route.request.url),
        route.fulfill(status=200, content_type="application/json", body="{}")))
    authed_page.add_init_script(
        "window.__copied = []; Object.defineProperty(navigator, 'clipboard', {value: "
        "{writeText: (t) => { window.__copied.push(t); return Promise.resolve(); }}})")
    authed_page.goto(f"{base_url}/", wait_until="domcontentloaded")

    def row(sid: str):
        return authed_page.locator(f'#sessionsList li[data-session-id="{sid}"]')

    for sid, _, mark in _MARKS:
        expect(row(sid)).to_be_visible(timeout=10_000)
        expect(row(sid).locator(".session-ring")).to_have_count(2)
        first = row(sid).locator(".session-ring").first
        expect(first).to_have_attribute(
            *(("data-ring", "cpu") if mark == "cpu" else ("data-mark", mark)))
        expect(first).to_have_attribute("aria-label", re.compile(r"\S"))
        expect(first.locator(".session-ring-icon")).to_have_count(
            0 if mark in ("cpu", "unknown") else 1)
    # The kebabs share one column, running chief or not.
    edges = stable_eval(authed_page.locator("#sessionsList"), """el => Array.from(
        el.querySelectorAll('.session-kebab'), k => Math.round(k.getBoundingClientRect().right))""")
    assert len(set(edges)) == 1 and len(edges) == len(_MARKS) + 1, edges

    # Swipe left copies the link and stops nothing.
    row("m-idle").evaluate(_SWIPE, -330)
    expect(authed_page.locator("#toast")).to_contain_text("link copied")
    assert authed_page.evaluate("window.__copied")[0].endswith("?session=m-idle")
    assert stops == []

    # Swipe right stops; the quitting mark stays for as long as the row does.
    row("m-work").evaluate(_SWIPE, 330)
    wait_until(authed_page, lambda: len(stops) == 1, "the stop POST")
    assert stops[0].endswith("/m-work/stop")
    expect(row("m-work").locator('.session-ring[data-mark="stopping"]')).to_have_attribute(
        "aria-label", "Quitting")

    # A pointer device highlights the whole row; a touch screen has no hover.
    if authed_page.evaluate("matchMedia('(hover: hover) and (pointer: fine)').matches"):
        surface_of = row("m-wait").locator(".action-row-swipe-surface")
        # The shared row lays its state fill over the card as an inset shadow.
        fill = "el => getComputedStyle(el).boxShadow"
        resting = surface_of.evaluate(fill)
        row("m-wait").locator(".session-kebab").hover()
        wait_until(authed_page, lambda: surface_of.evaluate(fill) != resting, "the row hover fill")


# A working row's CPU reading (the server's, already smoothed).
_LOAD = {"percent": 30, "hot": True, "cores_used": 4.8, "cores": 16, "memory_mb": 3277}
_PROCESSES = {"load": _LOAD, "state": "ok", "total": 1, "processes": [
    {"pid": 11, "name": "python.exe", "entry": "pytest", "cpu_percent": 22.0, "memory_mb": 900}]}


# A row's mark against its own row and text: where its centre sits, and the room
# between the text column's end and what the mark draws.
_MARK_GEOMETRY = """el => Array.from(el.querySelectorAll('li.session-item, li.chief-stopped-row'), li => {
  const box = (e) => e.getBoundingClientRect();
  const mark = li.querySelector('[data-ring="context"], .chief-verb');
  const share = li.querySelector('.session-ring');
  const m = box(mark), row = box(li);
  const main = li.querySelector('.action-row-main');
  const textEnd = box(main).right - parseFloat(getComputedStyle(main).paddingRight);
  const drawn = box(mark.querySelector('svg') || mark);
  return {sid: li.dataset.sessionId,
          x: Math.round(m.left + m.width / 2),
          y: Math.round(m.top + m.height / 2 - (row.top + row.height / 2)),
          gap: (share ? box(share) : drawn).left - textEnd,
          share: share ? Math.round(box(share).right) : null,
          kebab: box(li.querySelector('.session-kebab')).left - m.right};
})"""

def _check_cpu_figures(authed_page: Page, base_url: str) -> None:
    """Every row and the session's header draw one pair of rings, CPU then
    context, with the figure inside (a dash when unknown) and the details on
    hover; they take no click, and the menus open the processes."""
    sessions = [
        {**_SESSIONS[1], "session_id": "m-ring", "board_status": "working", "load": _LOAD,
         "chief_lane": True, "context_percent": 29},
        {**_SESSIONS[1], "session_id": "m-blind", "board_status": "working", "load": None},
        {**_SESSIONS[1], "session_id": "m-idle", "board_status": "idle", "load": _LOAD,
         "context_percent": 30},
        {**_SESSIONS[1], "session_id": "m-wait", "board_status": "awaiting-input", "load": None,
         "context_percent": 50},
    ]

    def json_route(pattern: str, body: dict) -> None:
        authed_page.route(re.compile(pattern), lambda route: route.fulfill(
            status=200, content_type="application/json", body=_json.dumps(body)))
    json_route(r".*/api/claude-code/sessions$", {"sessions": sessions})
    json_route(r".*/api/claude-code/sessions/m-ring/load$", _PROCESSES)
    authed_page.goto(f"{base_url}/", wait_until="domcontentloaded")

    def ring(sid: str, kind: str):
        return authed_page.locator(
            f'#sessionsList li[data-session-id="{sid}"] .session-ring[data-ring="{kind}"]')

    row = authed_page.locator('#sessionsList li[data-session-id="m-ring"]')
    share = ring("m-ring", "cpu")
    reading = "30% of machine · 4.8 of 16 cores · 3.2 GB RAM"
    expect(share).to_have_text("30")
    expect(share).to_have_attribute("data-hot", "true")
    expect(share).to_have_attribute("title", f"CPU {reading}")
    expect(ring("m-idle", "state")).to_have_attribute("title", f"Idle · CPU {reading}")
    expect(ring("m-blind", "cpu")).to_have_text("\u2013")
    expect(ring("m-blind", "cpu")).to_have_attribute("aria-label", "CPU and memory unknown")
    expect(ring("m-blind", "context")).to_have_text("\u2013")
    # The colour steps at exactly 30 and 50.
    for sid, percent, tier in (("m-ring", 29, "good"), ("m-idle", 30, "warn"), ("m-wait", 50, "danger")):
        expect(ring(sid, "context")).to_have_text(str(percent))
        expect(ring(sid, "context")).to_have_attribute("data-tier", tier)
        expect(ring(sid, "context")).to_have_attribute("title", f"Context window {percent}% used")

    for width in (1280, 390):
        authed_page.set_viewport_size({"width": width, "height": 844})
        marks = stable_eval(authed_page.locator("#sessionsList"), _MARK_GEOMETRY)
        # The stopped chief's Start is a row's mark too.
        assert len(marks) == len(sessions) + 1, marks
        assert len({mark["x"] for mark in marks}) == 1, (width, marks)
        assert all(abs(mark["y"]) <= 1 for mark in marks), (width, marks)
        # 8px is --space-sm.
        assert all(mark["gap"] >= 8 and mark["kebab"] >= 0 for mark in marks), (width, marks)
        assert len({mark["share"] for mark in marks if mark["share"]}) == 1, (width, marks)

    # A click on a ring does nothing; the row's menu opens the processes, except
    # on a phone, where the session view's menu does.
    sheet = authed_page.locator("#laneSheet")
    share.click()
    ring("m-ring", "context").click()
    expect(sheet).to_be_hidden()
    expect(authed_page.locator("#terminalOverlay")).to_be_hidden()
    row.locator(".session-kebab").click()
    processes = authed_page.locator('.session-menu [data-item="session-processes-btn"]')
    if is_phone(authed_page):
        expect(processes).to_have_count(0)
        authed_page.keyboard.press("Escape")
    else:
        processes.click()
        expect(sheet.locator("#laneRows li")).to_contain_text("python.exe · pytest")
        expect(sheet.locator("#laneRows li")).to_contain_text("CPU 22% · 900 MB RAM")
        authed_page.locator("#laneClose").click()

    # The header shows the row's pair on a desktop and a phone, in both views.
    context = {"percent": 29, "stale": False, "reason": None, "load": _LOAD}
    json_route(r".*/api/claude-code/sessions/m-ring/context$", context)
    row_rings = row.locator(".session-rings").inner_html()
    stub_session_mirror(authed_page)
    open_session_row(authed_page, row)
    header = authed_page.locator("#sessionRings .session-rings")
    for width in (1280, 390):
        authed_page.set_viewport_size({"width": width, "height": 844})
        for mode in ("chat", "terminal"):
            authed_page.locator(f"#sessionMode{mode.title()}").click()
            expect(header.locator('[data-ring="cpu"]')).to_have_text("30")
            expect(header.locator('[data-ring="context"]')).to_be_visible()
    assert header.inner_html() == row_rings
    header.locator('[data-ring="cpu"]').click()
    expect(sheet).to_be_hidden()
    authed_page.locator("#terminalMenu").click()
    authed_page.locator('.terminal-menu [data-item="overlay-processes-btn"]').click()
    expect(sheet.locator("#laneRows li")).to_contain_text("python.exe · pytest")
    expect(authed_page.locator("#laneOpen")).to_have_text("Done")
    authed_page.locator("#laneOpen").click()
    expect(sheet).to_be_hidden()
    expect(authed_page.locator("#terminalOverlay")).to_be_visible()

    # A reading that goes away is a dash, never a 0 or a kept figure.
    del context["load"]
    authed_page.locator("#sessionModeChat").click()
    expect(header.locator('[data-ring="cpu"]')).to_have_text("\u2013")

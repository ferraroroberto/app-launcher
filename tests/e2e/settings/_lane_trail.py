"""The lane wake trail in Settings > Diagnostics, walked inside the Settings sheets test: a full
one fits one phone screen, it follows the Window picker, and empty, unreadable and unreachable
read differently. The route is faked and the lanes are invented."""

from __future__ import annotations

from urllib.parse import parse_qs, urlparse

from playwright.sync_api import Page, Route, expect

from src.chief.lanes import wake_trail
from tests.e2e.fixtures.ui import close_settings_sheets, open_settings_sheet

TRAIL = "**/api/diagnostics/lane-trail?*"
INCIDENTS = "**/api/diagnostics/incidents"


def _turn(at: str, verdict: str, **more: object) -> dict:
    return {"at": f"2026-03-04T{at}", "verdict": verdict, "since_s": None, "ring": None, "ring_why": None,
            "chief": None, **more}


LANE = {
    "lane": "demo-repository#1234", "cause": "A", "idle_s": 4380, "ended": None, "earlier": 2,
    "why": "turn end debounced, not published, quiet 1h 13m",
    "turns": [_turn("10:27:09", "debounced", since_s=31),
              _turn("10:26:38", "published", ring="failed", ring_why="typed, but the chief started no turn",
                    chief="handled")],
}


def _trail(minutes: int, lanes: list, unreadable: tuple = ()) -> dict:
    return {"built_at": "2026-03-04T11:00:09", "minutes": minutes, "lanes": lanes, "more": 0,
            "unreadable": list(unreadable)}


def walk_lane_trail(page: Page) -> None:
    rows = page.locator("#laneTrail li")
    window = page.locator("#diagnosticsWindow")
    before = page.viewport_size
    # At its fullest the list also counts the lanes left out, which is one row more.
    answers = {"json": {**_trail(60, [LANE] * wake_trail.MAX_LANES), "more": 3}}

    def answer(route: Route) -> None:
        minutes = int(parse_qs(urlparse(route.request.url).query)["minutes"][0])
        kind, body = next(iter(answers.items()))
        if kind == "abort":
            route.abort()
        elif kind == "status":
            route.fulfill(status=body, json={"detail": "x"})
        else:
            route.fulfill(json={**body, "minutes": minutes})

    def now_answers(kind: str, body: object = None) -> None:
        answers.clear()
        answers[kind] = body

    page.route(INCIDENTS, lambda route: route.fulfill(json={"incidents": [], "error": ""}))
    page.route(TRAIL, answer)
    try:
        page.set_viewport_size({"width": 390, "height": 844})
        open_settings_sheet(page, "diagnosticsSheet")
        expect(rows).to_have_count(wake_trail.MAX_LANES + 2)
        expect(rows.last).to_have_text("3 older lanes not shown.")
        expect(rows.nth(1)).to_contain_text("demo-repository#1234 · 1h 13m since last turn end")
        expect(rows.nth(1)).to_contain_text("A: turn end debounced, not published, quiet 1h 13m")
        expect(rows.nth(1)).to_contain_text(
            "10:27 debounced (31s) · 10:26 published, ring failed (typed, but the chief started no turn), handled")
        # Apple's system font wraps a lane's turns onto a third line where Segoe UI
        # takes two, so every lane is sized at three: the same answer on either.
        spare = page.locator("#laneTrail").evaluate("""el => {
            const extra = [...el.querySelectorAll('li > div:nth-child(3)')].reduce((sum, turns) => {
                const line = parseFloat(getComputedStyle(turns).lineHeight);
                return sum + Math.max(0, 3 - Math.round(turns.getBoundingClientRect().height / line)) * line;
            }, 0);
            return el.closest('.settings-sheet-body').clientHeight - el.getBoundingClientRect().height - extra;
        }""")
        assert spare >= 0, f"the full trail is {-spare:.0f}px taller than one screen of the sheet"

        now_answers("json", _trail(60, []))
        for value, name in (("15", "last 15 minutes"), ("60", "last hour"), ("180", "last 3 hours")):
            window.select_option(value)
            expect(rows).to_have_text([f"Built at 11:00, covering the {name}.", "No lane turns in this window."])
        last = "Last read at 2026-03-04 11:00, covering the last 3 hours."
        now_answers("abort")
        window.select_option("15")
        expect(rows).to_have_text([f"Not known: the launcher did not answer.{last}"])
        now_answers("status", 500)
        window.select_option("60")
        expect(rows).to_have_text([f"Not known: the launcher returned an error (HTTP 500).{last}"])
        now_answers("json", _trail(60, [], ("doorbell log",)))
        window.select_option("180")
        expect(rows).to_have_text(
            ["Built at 11:00, covering the last 3 hours.", "Not readable: doorbell log.", "Lanes unknown."])
    finally:
        page.unroute(TRAIL)
        page.unroute(INCIDENTS)
        close_settings_sheets(page)
        if before:
            page.set_viewport_size(before)

"""Regression pin for #1522: the page header's CPU reading.

Every tab's header carries a small CPU reading left of the theme toggle: a
muted number at rest, attention or danger when the server or the hub says so,
"–" when the server could not read it (never "0%"). One tap opens a sheet
with total CPU, memory and the busiest three processes. The poll is one per
page, never per tab, and stops while the page is hidden.

The level is the server's (tests/unit/usage/test_system_load.py pins the rules); this
pins what the header draws for each, the sheet, and the hidden-page gate.
``/api/system/load`` is route-mocked with invented data before ``goto()``
and the poll is jumped on the fake clock (#1376), never waited out. The
launcher's health light rides the same poll, so its states and sheet are pinned here too.
"""
from __future__ import annotations

import io
import json
import re

import pytest
from PIL import Image, ImageChops
from playwright.sync_api import Page, expect

from tests.e2e import _fake_clock
from tests.e2e.code.test_code_tab_glance import _STALLED, _WAITING
from tests.e2e.code.test_code_tab_glance import _mock as _mock_sessions
from tests.e2e.fixtures.waits import (
    boot_retrying_static_failure,
    flush_requests,
    stable_eval,
)

pytestmark = pytest.mark.smoke

_POLL_MS = 10_000

_TABS = {
    "#tabClaude": "#paneClaude",
    "#tabApps": "#paneApps",
    "#tabJobs": "#paneJobs",
    "#tabLifeOS": "#paneLifeOS",
    "#tabBoard": "#paneBoard",
}


def _reading(level: str, cpu, reason=None) -> dict:
    known = cpu is not None
    return {
        "level": level,
        "reason": reason,
        "cpu": {"state": "ok", "percent": round(cpu), "owners": []} if known
        else {"state": "unknown", "percent": None, "owners": None},
        "memory": {"used_bytes": 48 * 1024**3, "total_bytes": 64 * 1024**3, "percent": 75.0}
        if known else None,
        "top": [
            {"name": "python (pytest)", "cores": 3.1},
            {"name": "node (server)", "cores": 1.0},
            {"name": "builder", "cores": 0.42},
        ] if known else [],
        "cores": 16 if known else None,
        "age_seconds": 1.0 if known else None,
    }


def _route_load(page: Page, current: dict, calls: list) -> None:
    def handle(route):
        calls.append(1)
        route.fulfill(status=200, content_type="application/json",
                      body=json.dumps(current["body"]))

    page.route(re.compile(r".*/api/system/load$"), handle)


def _boot(page: Page, base_url: str) -> None:
    """Open the page, and open it again if a ``/static/`` file failed (#1610).

    The reading's markup default is ``–`` / ``data-level="unknown"``; only
    ``system-load.js`` running ever changes it. A module that fails to load
    under gate load stops ``main.js`` outright, so the header stays at its
    default for the page's life and no wait recovers it.
    """
    boot_retrying_static_failure(
        page, lambda: page.goto(f"{base_url}/", wait_until="domcontentloaded")
    )


def _poll(page: Page) -> None:
    with page.expect_response(lambda r: r.url.endswith("/api/system/load")):
        _fake_clock.jump_interval(page, _POLL_MS, "fetchSystemLoad")


def _set_hidden(page: Page, hidden: bool) -> None:
    page.evaluate(
        """(hidden) => {
          Object.defineProperty(document, 'hidden', { configurable: true, get: () => hidden });
          document.dispatchEvent(new Event('visibilitychange'));
        }""",
        hidden,
    )


def _launcher(level: str, **facts) -> dict:
    return {"level": level, "why": None, "session_host": {"state": "ok", "detail": "answering"},
            "restart": {"state": "none"}, "doorbell": {"state": "ok", "failed": 0, "rings": 2}, **facts}


_RESTART = {"state": "recent", "at": "2026-01-15T09:30:00+00:00", "cause": "PC busy: CPU at 97%",
            "outcome": "came-back"}
_FAILING = {"state": "failing", "failed": 2, "rings": 3, "last_failed_at": "2026-01-15T09:40:00+00:00",
            "last_why": "typed, but the chief started no turn"}
# What the server says, the light's level, and a sheet row with its words.
_LIGHTS = [
    (_launcher("ok"), "ok", "doorbell", "2 rings, none failed"),
    (_launcher("attention", restart=_RESTART), "attention", "restart", "Last forced restart"),
    (_launcher("attention", doorbell=_FAILING), "attention", "doorbell", "2 of 3 rings failed"),
    (_launcher("danger", session_host={"state": "down", "detail": "not reachable"}), "danger", "host", "Not answering"),
    (_launcher("unknown", doorbell={"state": "unknown"}), "unknown", "doorbell", "Unknown"),
    ({"level": "unknown", "why": "stale"}, "unknown", "host", "Unknown"),
    (None, "unknown", "restart", "Unknown"),
]


def _assert_the_mark_is_centred(light) -> None:
    """The painted mark sits within 1px of the button's centre, the row's text line,
    by the app's own centring rather than the engine's button layout (#3411)."""
    assert light.evaluate("el => getComputedStyle(el).alignItems") == "center"
    shot = Image.open(io.BytesIO(light.screenshot(scale="css"))).convert("RGB")
    _, top, _, bottom = ImageChops.difference(shot, Image.new("RGB", shot.size, shot.getpixel((0, 0)))).getbbox()
    assert abs((top + bottom) / 2 - shot.height / 2) <= 1, (top, bottom, shot.height)


def _assert_the_health_light_says_each_state_and_goes_red_when_the_webapp_stops(
    page: Page, current: dict
) -> None:
    """The light beside the CPU reading: each level its own mark, the sheet's row
    behind it, and anything unread "unknown", never good. A poll the webapp does not
    answer turns it red on that same poll with the last answer's time, while an error
    it did send is an answer; the sheet opens during the outage."""
    light = page.locator("#paneClaude > .home-head .health-light")
    sheet = page.locator("#launcherSheet")
    body = page.locator("#launcherSheetBody")
    marks = {}
    for facts, level, row, words in _LIGHTS:
        current["body"] = {**_reading("normal", 20.0), "launcher": facts}
        _poll(page)
        expect(light).to_have_attribute("data-level", level)
        _assert_the_mark_is_centred(light)
        marks[level] = light.evaluate(
            "el => { const s = getComputedStyle(el, '::after');"
            " return [s.clipPath, s.borderRadius, s.borderTopWidth].join(); }")
        light.click()
        expect(body.locator(f"[data-row='{row}']")).to_contain_text(words)
        expect(body.locator("[data-row='webapp']")).to_contain_text("Answering")
        if facts and facts.get("restart") == _RESTART:
            expect(body).to_contain_text("PC busy: CPU at 97% · Came back")
        if facts and facts.get("doorbell") == _FAILING:
            expect(body).to_contain_text("typed, but the chief started no turn")
        page.locator("#launcherSheetDone").click()
    assert len(set(marks.values())) == 4, f"two states share a shape: {marks}"

    load = re.compile(r".*/api/system/load$")
    down = [lambda route: route.abort("connectionrefused"),
            lambda route: route.fulfill(status=502, content_type="text/html", body="<h1>Bad gateway</h1>")]
    for outage in down:
        page.route(load, outage)
        _fake_clock.jump_interval(page, _POLL_MS, "fetchSystemLoad")
        expect(light).to_have_attribute("data-level", "danger")
        expect(light).to_have_attribute("aria-label", re.compile(r"not answering, last answer at \d\d:\d\d"))
        light.click()
        expect(body.locator("[data-row='webapp']")).to_contain_text("Not answering")
        expect(body.locator("[data-row='answer']")).to_contain_text(re.compile(r"\d\d:\d\d"))
        expect(body.locator("[data-row='host']")).to_contain_text("Unknown")
        page.locator("#launcherSheetDone").click()
        page.unroute(load, outage)
        current["body"] = {**_reading("normal", 20.0), "launcher": _launcher("ok")}
        _poll(page)
        expect(light).to_have_attribute("data-level", "ok")

    refused = lambda route: route.fulfill(  # noqa: E731
        status=500, content_type="application/json", body=json.dumps({"detail": "broken"}))
    page.route(load, refused)
    _poll(page)
    expect(light).to_have_attribute("data-level", "unknown")
    page.unroute(load, refused)

    page.route(re.compile(r".*/api/diagnostics/incidents$"), lambda route: route.fulfill(
        status=200, content_type="application/json",
        body=json.dumps({"error": "", "incidents": [{
            "at": "2026-01-15T09:30:00", "cause": "PC busy: CPU at 97%", "outcome": "came-back",
            "trigger": "restart raised", "health": "wedged", "failed_probes": 5, "error": "", "still": ""}]})))
    light.click()
    page.locator("#launcherSheetDiagnostics").click()
    expect(sheet).to_be_hidden()
    expect(page.locator("#diagnosticsSheet")).to_be_visible()
    # Opened from here, not from its Settings row: it still reads its list.
    expect(page.locator("#diagnosticsIncidents")).to_contain_text("PC busy: CPU at 97%")
    expect(page.locator("#laneTrail")).to_contain_text("covering the last hour")
    page.keyboard.press("Escape")
    expect(page.locator("#diagnosticsSheet")).to_be_hidden()
    page.locator("#paneSettings .settings-page-close").click()
    expect(page.locator("#paneSettings")).to_be_hidden()


@pytest.mark.iphone
def test_every_header_shows_the_reading_and_its_four_states(
    authed_page: Page, base_url: str
) -> None:
    """The first load of ``system-load.js`` is cut (#1610, formerly
    ``test_a_failed_script_load_gets_one_fresh_boot``), or of the bundle's
    entry, which carries it: that page boots without ``main.js`` and the
    header keeps its markup default, so every reading below comes from the
    one fresh boot ``_boot`` gives it."""
    page = authed_page
    current = {"body": _reading("normal", 42.4)}
    calls: list = []
    _route_load(page, current, calls)
    navigations: list = []
    cut: list = []
    page.on("framenavigated", lambda f: navigations.append(1) if f == page.main_frame else None)

    def _cut_first_load(route) -> None:
        # The page asks for the file more than once per load, so cut every ask
        # of the first load, not just the first ask.
        if len(navigations) <= 1:
            cut.append(1)
            route.abort()
        else:
            route.continue_()

    page.route(re.compile(r".*/static/(system-load|js-bundle/main)\.js(\?.*)?$"), _cut_first_load)
    _fake_clock.install(page)
    _boot(page, base_url)
    assert cut, "the script was never requested"
    expect(page.locator("#paneClaude > .home-head .cpu-reading")).to_have_text("42%")

    # One reading per page header, the five tabs' and the Coding page's; the Settings page's is title and close only.
    expect(page.locator(".home-head .cpu-reading")).to_have_count(6)
    expect(page.locator("#paneFlow > .home-head .cpu-reading")).to_have_text("42%")

    # Every tab: the muted reading, left of the theme toggle, in the one row.
    for tab, pane in _TABS.items():
        page.locator(tab).click()
        reading = page.locator(f"{pane} > .home-head .cpu-reading")
        expect(reading).to_have_text("42%")
        expect(reading).to_have_attribute("data-level", "normal")
        boxes = stable_eval(
            page.locator(f"{pane} > .home-head"),
            """(head) => {
              const r = (sel) => head.querySelector(sel).getBoundingClientRect();
              const h = head.getBoundingClientRect();
              return { head: h.height, overflow: head.scrollWidth - head.clientWidth,
                       lightRight: r('.health-light').right, cpuLeft: r('.cpu-reading').left,
                       cpuRight: r('.cpu-reading').right, toggleLeft: r('.theme-toggle-btn').left,
                       gearRight: r('.settings-open-btn').right, headRight: h.right };
            }""",
        )
        assert boxes["head"] <= 60, f"{pane}: the header wrapped ({boxes['head']}px)"
        assert boxes["overflow"] <= 0, f"{pane}: the header overflows by {boxes['overflow']}px"
        assert boxes["lightRight"] <= boxes["cpuLeft"], f"{pane}: the health light is not left of the reading"
        assert boxes["cpuRight"] <= boxes["toggleLeft"], f"{pane}: the reading is not left of the toggle"
        assert boxes["gearRight"] <= boxes["headRight"], f"{pane}: the gear is pushed off the card"

    reading = page.locator("#paneBoard > .home-head .cpu-reading")
    muted = reading.evaluate("el => getComputedStyle(el).color")

    # Attention: the server says the high has held for minutes.
    current["body"] = _reading("attention", 76.0)
    _poll(page)
    expect(reading).to_have_text("76%")
    expect(reading).to_have_attribute("data-level", "attention")
    expect(reading).to_have_attribute("aria-label", re.compile(r"^CPU 76%, high for 2 minutes\."))
    attention = reading.evaluate("el => getComputedStyle(el).color")
    assert attention != muted, "attention must ring in its tone, not stay muted"

    # Danger.
    current["body"] = _reading("danger", 97.0)
    _poll(page)
    expect(reading).to_have_text("97%")
    expect(reading).to_have_attribute("data-level", "danger")
    danger = reading.evaluate("el => getComputedStyle(el).color")
    assert danger not in (muted, attention), "danger must be its own tone"

    # Unknown: a dash, never 0%.
    current["body"] = _reading("unknown", None, reason="error")
    _poll(page)
    expect(reading).to_have_text("–")
    expect(reading).to_have_attribute("data-level", "unknown")

    # Back to normal: the colour goes quiet again.
    current["body"] = _reading("normal", 12.0)
    _poll(page)
    expect(reading).to_have_text("12%")
    expect(reading).to_have_attribute("data-level", "normal")

    page.locator("#tabClaude").click()
    _assert_the_health_light_says_each_state_and_goes_red_when_the_webapp_stops(page, current)


@pytest.mark.iphone
def test_the_reading_never_hides_and_the_status_shortens_instead(
    authed_page: Page, base_url: str
) -> None:
    """The reading shows at every width with every tone (owner decision on
    #1838). Where the two exception parts no longer fit beside it (390px),
    the line wears each part's compact form, whole and uncut (design.md
    page-header: no ellipsis may cut the exception). At 1280px both fit, so
    the full words stay.

    First, formerly ``test_a_short_toned_status_keeps_its_words_beside_the_reading_on_the_phone``:
    a phone header is always narrow, but "1 needs you" alone leaves room
    beside the reading, so both show in full. The compact form is worn only
    when the measured line would be cut, never on the width alone. The
    sessions route reads its list per request, so a boot shows each list."""
    page = authed_page
    page.set_viewport_size({"width": 390, "height": 844})
    current = {"body": _reading("normal", 30.0)}
    _route_load(page, current, [])
    sessions = [_WAITING]
    _mock_sessions(page, sessions)
    _boot(page, base_url)

    status = page.locator("#homeHeadStatus")
    reading = page.locator("#paneClaude > .home-head .cpu-reading")
    expect(status).to_have_text("1 needs you")
    expect(reading).to_have_text("30%")
    expect(reading).to_be_visible()
    assert stable_eval(status, "(el) => el.scrollWidth - el.clientWidth") <= 0

    sessions.append(_STALLED)
    for width in (390, 1280):
        page.set_viewport_size({"width": width, "height": 844})
        current["body"] = _reading("normal", 30.0)
        _boot(page, base_url)
        expect(status).to_have_text(
            "1 stalled · 1 needs you" if width > 500 else "1 stalled · 1 you"
        )
        expect(reading).to_have_text("30%")
        expect(reading).to_be_visible()
        assert stable_eval(status, "(el) => el.scrollWidth - el.clientWidth") <= 0, width

        current["body"] = _reading("danger", 96.0)
        with page.expect_response(lambda r: r.url.endswith("/api/system/load")):
            _set_hidden(page, False)  # a foreground return reads at once
        expect(reading).to_have_text("96%")
        expect(reading).to_be_visible()


def _assert_the_sheet_groups_a_burn_and_shows_what_the_rows_leave_out(
    page: Page, current: dict
) -> None:
    """Formerly ``test_the_sheet_groups_a_burn_and_shows_what_the_rows_leave_out``.

    #1646: 16 burners are one row with their count, a lone process keeps a
    plain row (never "×1"), and "Everything else" closes the gap to the CPU
    line. A remainder that rounds to nothing draws no row."""
    body_json = _reading("danger", 100.0)
    body_json["top"] = [
        {"name": "python", "cores": 11.2, "count": 16, "owner": "fleet-config-wt-1440"},
        {"name": "vmmemWSL", "cores": 1.6, "count": 1, "owner": None},
        {"name": "MsMpEng", "cores": 0.9, "count": 1, "owner": None},
    ]
    body_json["other_cores"] = 2.3  # 16.0 - 13.7
    current["body"] = body_json
    _poll(page)

    page.locator("#paneClaude > .home-head .cpu-reading").click()
    body = page.locator("#cpuSheetBody")
    first = body.locator("[data-row='top-0']")
    expect(first).to_contain_text("python ×16 · fleet-config-wt-1440")
    expect(first).to_contain_text("11.2 cores")
    for lone in ("top-1", "top-2"):
        expect(body.locator(f"[data-row='{lone}']")).not_to_contain_text("×")
    other = body.locator("[data-row='other']")
    expect(other).to_have_text(re.compile(r"Everything else\s*2\.3 cores"))
    expect(other).to_have_class(re.compile(r"usage-sheet-row"))  # the sheet's own row style
    # The remainder is the last row, after the processes it completes.
    expect(body.locator("[data-row]").last).to_have_attribute("data-row", "other")

    # Nothing left over: no row, rather than "0 cores".
    current["body"] = {**body_json, "other_cores": 0.0}
    page.locator("#cpuSheetDone").click()
    _poll(page)
    page.locator("#paneClaude > .home-head .cpu-reading").click()
    expect(page.locator("#cpuSheetBody [data-row='top-0']")).to_be_visible()
    expect(page.locator("#cpuSheetBody [data-row='other']")).to_have_count(0)
    page.locator("#cpuSheetDone").click()


def _assert_an_unreadable_sample_says_why_in_the_sheet(page: Page, current: dict) -> None:
    """Formerly ``test_an_unreadable_sample_says_why_in_the_sheet``: a dash on
    the header, and the sheet names why."""
    current["body"] = _reading("unknown", None, reason="stale")
    _poll(page)
    reading = page.locator("#paneClaude > .home-head .cpu-reading")
    expect(reading).to_have_text("–")
    reading.click()
    expect(page.locator("#cpuSheetBody [data-row='cpu']")).to_contain_text("No reading from local-llm-hub")
    expect(page.locator("#cpuSheetBody [data-row='top-none']")).to_contain_text("Last reading is too old")
    expect(page.locator("#cpuSheetBody [data-row^='top-']:not([data-row='top-none'])")).to_have_count(0)
    page.locator("#cpuSheetClose").click()

    # No hub reading beside a good sample: a dash, never the sample's number.
    current["body"] = {**_reading("normal", 20.0), "cpu": {"state": "unknown"}}
    _poll(page)
    expect(reading).to_have_text("–")
    reading.click()
    expect(page.locator("#cpuSheetBody [data-row='cpu']")).to_contain_text("No reading from local-llm-hub")
    expect(page.locator("#cpuSheetBody [data-row='top-0']")).to_be_visible()
    page.locator("#cpuSheetClose").click()


def _assert_the_poll_stops_while_the_page_is_hidden(
    page: Page, current: dict, calls: list
) -> None:
    """Formerly ``test_the_poll_stops_while_the_page_is_hidden``: one poll for
    the page, never per tab, and none while the page is hidden."""
    current["body"] = _reading("normal", 20.0)
    _poll(page)
    expect(page.locator("#paneClaude > .home-head .cpu-reading")).to_have_text("20%")
    seen = len(calls)

    # A tab switch adds no request of its own: one poll for the page.
    page.locator("#tabApps").click()
    page.locator("#tabBoard").click()
    flush_requests(page)
    assert len(calls) == seen, "a tab switch fetched the reading"

    # Hidden: two whole periods pass and nothing is asked.
    _set_hidden(page, True)
    _fake_clock.advance(page, _POLL_MS)
    _fake_clock.advance(page, _POLL_MS)
    flush_requests(page)
    assert len(calls) == seen, f"polled {len(calls) - seen}x while hidden"

    # Back in the foreground: one read at once.
    with page.expect_response(lambda r: r.url.endswith("/api/system/load")):
        _set_hidden(page, False)
    assert len(calls) == seen + 1


def test_the_tap_sheet_lists_cpu_memory_and_the_top_three(
    authed_page: Page, base_url: str
) -> None:
    """The sheet's rows, then on the same load (each reading a poll on the
    fake clock) a grouped burn, an unreadable sample and the hidden-page
    gate, which runs last because it leaves the Board open."""
    page = authed_page
    current = {"body": _reading("danger", 93.0)}
    calls: list = []
    _route_load(page, current, calls)
    _fake_clock.install(page)
    _boot(page, base_url)

    reading = page.locator("#paneClaude > .home-head .cpu-reading")
    expect(reading).to_have_text("93%")
    reading.click()
    sheet = page.locator("#cpuSheet")
    expect(sheet).to_be_visible()
    body = sheet.locator("#cpuSheetBody")
    expect(body.locator("[data-row='cpu']")).to_contain_text("93% of 16 cores")
    expect(body.locator("[data-row='cpu'] .usage-sheet-value")).to_have_attribute("data-tone", "danger")
    expect(body.locator("[data-row='memory']")).to_contain_text("48 of 64 GB (75%)")
    expect(body.locator("[data-row^='top-']")).to_have_count(3)
    expect(body.locator("[data-row='top-0']")).to_contain_text("python (pytest)")
    expect(body.locator("[data-row='top-0']")).to_contain_text("3.1 cores")
    expect(body.locator("[data-row='top-1']")).to_contain_text("1 core")
    page.locator("#cpuSheetDone").click()
    expect(sheet).to_be_hidden()

    _assert_the_sheet_groups_a_burn_and_shows_what_the_rows_leave_out(page, current)
    _assert_an_unreadable_sample_says_why_in_the_sheet(page, current)
    _assert_the_poll_stops_while_the_page_is_hidden(page, current, calls)

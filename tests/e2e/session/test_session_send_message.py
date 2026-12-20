"""Send from a session's Chat mode, for both session kinds (#967 → #975 → #983).

The shared composer (``composer.js``, #980) is mounted under the chat pane
(``#chatComposeBar``) for every session kind. ➤ Send POSTs
``{"data", "submit": true}`` to the kind-agnostic ``/input`` route and toasts
the route's own verdict in its own words — ``confirmed`` / ``unconfirmed`` /
``pending`` (202) — with a detached session's ``delivered: "unconfirmed"``
reading *Sent, not confirmed* and never as a failure; a failed send keeps the
draft. Attach uploads ``?inline=1`` and appends the stored path, which a
detached session can take too; the ⌨ keys are disabled for a detached
session; an agent never probed for console input keeps the composer but not
➤ Send. The gear menu's Send message item and its dialog are gone.

Tests key on class hooks scoped to the mount (``#chatComposeBar
.composer-*``), never ids (#980's decision). Boot fetches are stubbed before
``goto()`` (#510) and every geometry read goes through ``stable_read``
(#680): the sessions list re-renders on its poll.
"""

from __future__ import annotations

import base64
import json as _json
import re

import pytest
from playwright.sync_api import Page, expect

from tests.e2e._readaloud_menu import stub_hub_health, wait_for_hub_probe
from tests.e2e.fixtures.ui import open_session_row, stub_session_mirror
from tests.e2e.fixtures.usage_events import capture_taps
from tests.e2e.fixtures.waits import stable_read, wait_until

pytestmark = [pytest.mark.smoke, pytest.mark.iphone]

_SID = "s-send-967"

COMPOSER = "#chatComposeBar"
INPUT = f"{COMPOSER} .composer-input"
SEND = f"{COMPOSER} .composer-send"
KEYS = f"{COMPOSER} .composer-keys"
ATTACH_INPUT = f"{COMPOSER} .composer-attach-input"

# 1x1 transparent PNG — smallest valid image the session-host will accept.
# Named `e2e-stub-…` on purpose: the marker conftest's upload-leak check
# scans for (issue #922).
_PNG_1x1 = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAAC0lEQVR42mNk"
    "YAAAAAYAAjCB0C8AAAAASUVORK5CYII="
)
_PATH_RE = re.compile(r"\.launcher-tmp.*\.png$")

_UNCONFIRMED_DETACHED = {
    "ok": True, "bytes": 8, "submit": True,
    "delivered": "unconfirmed", "reason": "unverified", "ingested": None,
    "submitted": True, "submit_confirmed": None, "submit_state": "unconfirmed",
    "waited_ms": 0, "deferred": False, "units": 8, "error": None,
}


def _pty_verdict(reason: str, submit_state: str, *, delivered: bool, deferred: bool = False) -> dict:
    return {
        "ok": True, "bytes": 8, "submit": True, "delivered": delivered,
        "reason": reason, "ingested": True, "submitted": submit_state in ("confirmed", "unconfirmed"),
        "submit_confirmed": True if submit_state == "confirmed" else None,
        "submit_state": submit_state, "waited_ms": 40, "deferred": deferred,
    }


def _mock_sessions_list(page: Page, *, sid: str = _SID, kind: str = "remote", agent: str = "claude") -> None:
    page.route(
        re.compile(r".*/api/claude-code/sessions$"),
        lambda route: route.fulfill(
            status=200, content_type="application/json",
            body=_json.dumps({"sessions": [{
                "session_id": sid,
                "kind": kind,
                "agent": agent,
                "project_dir": "E:/automation/sendproj",
                "name": "sendproj",
                "alive": True,
                "started_at": "2026-09-14T12:00:00Z",
                "live_title": "",
                "prompt_title": "",
                "manual_title": "Send demo",
                "web_url": "",
            }]}),
        ),
    )
    # #510: git-status is a git-subprocess-backed boot fetch; stub it so a
    # late response can't rebuild the DOM under a click.
    page.route(
        re.compile(r".*/api/claude-code/git-status$"),
        lambda route: route.fulfill(
            status=200, content_type="application/json",
            body=_json.dumps({"projects": []}),
        ),
    )


def _transcript(sid: str) -> dict:
    return {
        "available": True, "source": "native", "reason": None, "session_id": sid,
        "next_cursor": None,
        "entries": [
            {"kind": "user", "timestamp": "2026-09-15T06:20:00Z",
             "text": "this is a test", "truncated": False, "sidechain": False},
            {"kind": "assistant", "timestamp": "2026-09-15T06:20:05Z",
             "text": "Got it.", "truncated": False, "sidechain": False},
        ],
    }


def _mock_transcript(page: Page, calls: list, *, sid: str = _SID) -> None:
    def _handler(route):
        calls.append(route.request.url)
        route.fulfill(status=200, content_type="application/json", body=_json.dumps(_transcript(sid)))

    page.route(re.compile(r".*/api/claude-code/sessions/" + sid + r"/transcript(\?.*)?$"), _handler)


def _mock_input(page: Page, captured: dict, responses: list, *, sid: str = _SID) -> None:
    """Serve ``responses`` — ``(status, body)`` pairs — one per call, in order."""
    def _handler(route):
        captured["body"] = route.request.post_data_json
        captured["calls"] = captured.get("calls", 0) + 1
        status, body = responses.pop(0)
        route.fulfill(status=status, content_type="application/json", body=_json.dumps(body))

    page.route(re.compile(r".*/api/claude-code/sessions/" + sid + r"/input$"), _handler)


def _open_row(page: Page, sid: str = _SID):
    row = page.locator(f'#sessionsList li[data-session-id="{sid}"]')
    expect(row.locator(".name")).to_have_text("Send demo", timeout=10_000)
    return row


def _open_session_menu(page: Page, sid: str = _SID, mode: str | None = None):
    """Open the session overlay's ⋮ menu — since #1025 the only per-session
    menu there is (the row's own gear menu is gone; its items live here and,
    for Chat/Terminal, in the bar's segmented toggle)."""
    stub_session_mirror(page)
    stub_hub_health(page)
    open_session_row(page, _open_row(page, sid), mode=mode)
    wait_for_hub_probe(page)
    page.locator("#terminalMenu").click()
    menu = page.locator(".terminal-menu")
    expect(menu).to_be_visible()
    return menu


def _open_chat(page: Page, sid: str = _SID) -> None:
    # #982 Chat mode, reached the way a finger reaches it since #1025: tap the
    # row, then the bar's Chat segment.
    stub_session_mirror(page)
    open_session_row(page, _open_row(page, sid), mode="chat")
    expect(page.locator("#transcriptList .tr-user").first).to_contain_text("this is a test")


def _wait_for_calls(page: Page, calls: list, n: int) -> None:
    wait_until(page, lambda: len(calls) >= n, f"{n} transcript request(s)",
               timeout_ms=10_000)


_DETACHED_SID = "s-send-967-detached"

# Chat mode's full set (#982): the chat-only rows sit between Copy link and
# Stop, and nothing named Send appears for either kind. Changed files (#1349)
# follows Copy link in both modes; the read-aloud rows follow Links with the
# hub up; Compact (#1218) sits last in the safe group, then Stop (an Esc, for
# a full-control session only) right above Stop and kill.
_DETACHED_CHAT_MENU = ["Rename", "Copy link", "Download snapshot", "Changed files", "Show repo diff", "Background tasks",
                       "Links", "Read aloud", "Summarize & read", "Hide steps", "Hide automatic", "Compact",
                       "Stop and kill"]
_CHAT_MENU = _DETACHED_CHAT_MENU[:-1] + ["Stop", "Stop and kill"]


def _assert_menu_is_a_vertical_icon_and_label_list(menu) -> None:
    """#967's shape contract for the shared row-menu component, on the
    overlay's ⋮ menu in Terminal mode: Rename · Copy link · Download snapshot ·
    Changed files · Show repo diff · Background tasks · Links · Read aloud · Summarize & read · Compact · Stop ·
    Stop and kill (the chat-only rows are detached from the DOM, not hidden — #982;
    Changed files and Compact show in both modes for a Claude session —
    #1349, #1218)."""
    buttons = menu.locator("button")
    expect(buttons).to_have_count(12)
    labels = menu.locator(".row-menu-label")
    expect(labels).to_have_text(["Rename", "Copy link", "Download snapshot", "Changed files", "Show repo diff", "Background tasks", "Links", "Read aloud", "Summarize & read", "Compact", "Stop", "Stop and kill"])
    # Every item names its usage-log id, so each tap is counted.
    expect(menu.locator("button:not([data-track])")).to_have_count(0)
    for i in range(6):
        expect(buttons.nth(i).locator("svg.icon")).to_have_count(1)
        expect(labels.nth(i)).to_be_visible()

    def _boxes():
        bs = [buttons.nth(i).bounding_box() for i in range(4)]
        return bs if all(bs) else None

    boxes = stable_read(_boxes)
    assert boxes is not None
    xs = {round(b["x"]) for b in boxes}
    assert len(xs) == 1, f"menu rows are not stacked in one column: {boxes}"
    ys = [b["y"] for b in boxes]
    assert ys == sorted(ys) and len(set(round(y) for y in ys)) == 4, f"rows are not vertical: {ys}"
    for b in boxes:
        assert b["height"] >= 44 - 1, f"row under the 44px hit-target floor: {b}"
        assert b["width"] >= 150, f"row too narrow for icon + label: {b}"
    # Existing hooks the smoke test relies on survive.
    expect(menu.locator("[data-item=action-stop-close]")).to_have_count(1)
    expect(menu.locator('button[aria-label="Stop and kill session"]')).to_have_attribute(
        "data-item", "action-stop-close"
    )


def _assert_chat_menu_has_no_send_and_compacts(page: Page, menu, captured: dict, labels: list) -> None:
    """#983: the chat composer covers both kinds, so no menu offers Send. ⋮
    Compact sends /compact through the same /input route Chat's Send uses,
    and the toast names the verdict (#1218)."""
    expect(menu.locator('button[aria-label="Send message"]')).to_have_count(0)
    expect(menu.locator(".row-menu-label")).to_have_text(labels)
    expect(page.locator("#sessionSendDialog")).to_have_count(0)
    _clear_toast(page)
    menu.locator('button[aria-label="Compact conversation"]').click()
    expect(page.locator("#toast")).to_contain_text("Compact: Sent")
    assert captured["body"] == {"data": "/compact", "submit": True}
    assert captured["calls"] == 1


def test_session_menu_is_a_vertical_list_with_no_send_item_for_either_kind(
    authed_page: Page, base_url: str
) -> None:
    # Since #1025 the row has no menu at all, so the surface to check is the
    # overlay's ⋮ — the only per-session menu left (the vendored row-menu
    # since #1565, so the shape contract is unchanged). One page holds a
    # full-control and a detached row: the full-control one is read in
    # Terminal then Chat mode, the detached one in Chat.
    def _row_body(sid: str, kind: str) -> dict:
        return {"session_id": sid, "kind": kind, "agent": "claude",
                "project_dir": "E:/automation/sendproj", "name": "sendproj", "alive": True,
                "started_at": "2026-09-14T12:00:00Z", "live_title": "", "prompt_title": "",
                "manual_title": "Send demo", "web_url": ""}

    _mock_sessions_list(authed_page)
    authed_page.route(
        re.compile(r".*/api/claude-code/sessions$"),
        lambda route: route.fulfill(status=200, content_type="application/json", body=_json.dumps(
            {"sessions": [_row_body(_SID, "pty"), _row_body(_DETACHED_SID, "remote")]})),
    )
    verdict = {"ok": True, "delivered": True, "submit_state": "confirmed"}
    full_control: dict = {}
    detached: dict = {}
    _mock_input(authed_page, full_control, [(200, verdict)])
    _mock_input(authed_page, detached, [(200, verdict)], sid=_DETACHED_SID)
    interrupts: list = []
    authed_page.route(
        re.compile(r".*/api/claude-code/sessions/[^/]+/interrupt$"),
        lambda route: (
            interrupts.append(route.request.url),
            route.fulfill(status=200, content_type="application/json",
                          body=_json.dumps({"ok": True, "delivered": "unconfirmed", "key": "Esc"})),
        )[-1],
    )
    taps = capture_taps(authed_page)
    authed_page.goto(f"{base_url}/", wait_until="domcontentloaded")

    menu = _open_session_menu(authed_page, mode="terminal")
    _assert_menu_is_a_vertical_icon_and_label_list(menu)
    authed_page.locator("#terminalMenu").click()
    expect(menu).to_be_hidden()
    authed_page.locator("#sessionModeChat").click()
    expect(authed_page.locator("#terminalOverlay")).to_have_attribute("data-mode", "chat")
    authed_page.locator("#terminalMenu").click()
    expect(menu).to_be_visible()
    _assert_chat_menu_has_no_send_and_compacts(authed_page, menu, full_control, _CHAT_MENU)
    # Stop presses Esc through /interrupt, leaves the session open, and the
    # toast says only what is known: the key went in.
    authed_page.locator("#terminalMenu").click()
    menu.locator('button[aria-label="Stop the current action"]').click()
    expect(authed_page.locator("#toast")).to_contain_text("Stop sent: Esc pressed, the session stays open")
    assert len(interrupts) == 1 and _SID in interrupts[0], interrupts
    expect(authed_page.locator("#terminalOverlay")).to_be_visible()
    assert taps("terminal.session-menu.") == [
        "terminal.session-menu.compact", "terminal.session-menu.stop",
    ]

    authed_page.locator("#terminalBack").click()
    expect(authed_page.locator("#terminalOverlay")).to_be_hidden()
    open_session_row(authed_page, _open_row(authed_page, _DETACHED_SID), mode="chat")
    authed_page.locator("#terminalMenu").click()
    expect(menu).to_be_visible()
    _assert_chat_menu_has_no_send_and_compacts(authed_page, menu, detached, _DETACHED_CHAT_MENU)
    assert full_control["calls"] == 1, "the detached Compact went to the full-control session"


# Every /input held in the page until the test releases it: a send that "takes
# a moment" (#1239), for exactly as long as the test needs to look at the
# button mid-flight, instead of a fixed guess at it.
_SLOW_INPUT = """
(() => {
  const realFetch = window.fetch.bind(window);
  window.__heldInput = [];
  window.fetch = (url, opts) => {
    if (String(url).endsWith('/input')) {
      return new Promise((release) => {
        window.__heldInput.push(() => release(realFetch(url, opts)));
      });
    }
    return realFetch(url, opts);
  };
})()
"""


def _release_input(page: Page) -> None:
    """Let the held /input send(s) leave. Waits for the send to be held first,
    so the release can never run ahead of the tap that causes it."""
    page.wait_for_function("() => window.__heldInput.length > 0")
    page.evaluate("() => window.__heldInput.splice(0).forEach((go) => go())")


def test_chat_composer_sends_to_detached_session_and_refreshes(
    authed_page: Page, base_url: str, browser_name: str
) -> None:
    captured: dict = {}
    calls: list = []
    authed_page.add_init_script(_SLOW_INPUT)
    _mock_sessions_list(authed_page)
    _mock_transcript(authed_page, calls)
    _mock_input(authed_page, captured, [
        (502, {"detail": "console input failed — NOT typed, no submit was sent"}),
        (200, _UNCONFIRMED_DETACHED),
        (200, _UNCONFIRMED_DETACHED),
        (200, _UNCONFIRMED_DETACHED),
    ])

    authed_page.goto(f"{base_url}/", wait_until="domcontentloaded")
    _open_chat(authed_page)
    field = authed_page.locator(INPUT)
    send = authed_page.locator(SEND)
    expect(authed_page.locator(COMPOSER)).to_be_visible()
    expect(field).to_have_attribute("placeholder", "Message for the agent")
    expect(authed_page.locator("#chatNote")).to_contain_text("not confirmed")
    # A detached session has no PTY: the keys render disabled, in place.
    expect(authed_page.locator(KEYS)).to_be_disabled()
    expect(send).to_be_enabled()
    if browser_name == "webkit":
        # The phone's floating nav pill hides under the overlay, so it can't
        # sit on top of the composer.
        expect(authed_page.locator("nav.tabs")).to_be_hidden()

    box = stable_read(lambda: send.bounding_box())
    viewport = authed_page.viewport_size
    assert box is not None and box["y"] + box["height"] <= viewport["height"], box
    assert box["width"] >= 44 - 1 and box["height"] >= 44 - 1, box

    # A failed send keeps the text to retry and never says "sent".
    field.fill("continue")
    send.click()
    _release_input(authed_page)
    toast = authed_page.locator("#toast")
    expect(toast).to_have_class(re.compile(r"\berror\b"))
    expect(toast).to_contain_text("Send failed")
    expect(toast).not_to_contain_text("Sent")
    expect(field).to_have_value("continue")
    expect(send).to_be_enabled()

    # The retry lands: box cleared, the unconfirmed wording (not a failure),
    # then one reload of the newest page.
    send.click()
    # #1239: while it is in flight Send is held and *looks* held, so a second
    # tap cannot send the message twice. It used to be disabled at full
    # accent, indistinguishable from a live button.
    expect(send).to_be_disabled()
    expect(send).to_have_class(re.compile(r"\bis-sending\b"))
    expect(send).to_have_attribute("aria-busy", "true")
    send.click(force=True)
    _release_input(authed_page)
    expect(field).to_have_value("")
    expect(send).not_to_have_class(re.compile(r"\bis-sending\b"))
    expect(send).not_to_have_attribute("aria-busy", "true")
    assert captured["body"] == {"data": "continue", "submit": True}
    assert captured["calls"] == 2
    expect(toast).to_contain_text("Sent, not confirmed")
    expect(toast).not_to_have_class(re.compile(r"\berror\b"))
    _wait_for_calls(authed_page, calls, 2)
    # #1050: the sent turn arrives through live refresh — a forward-cursor
    # tick — rather than the full page reload this used to do, so the pane
    # keeps its scroll position and open cards. Pinned as "exactly one page
    # load, and at least one tick after it" rather than a call count, which
    # a live view no longer has a fixed one of.
    pages = [u for u in calls if "after=" not in u]
    assert len(pages) == 1, f"the send reloaded the whole transcript: {calls}"
    assert any("after=" in u for u in calls), f"no live tick after the send: {calls}"
    expect(authed_page.locator("#transcriptList .tr-user")).to_have_count(1)

    _assert_mod_enter_sends(authed_page, captured)


# The four verdicts a full-control send can come back with, in an order where
# each toast reads differently from the one before it, so every wording check
# waits on its own send rather than passing on the previous toast.
_FULL_CONTROL_SENDS = [
    (200, _pty_verdict("ok", "confirmed", delivered=True), r"^\W*Sent$", False),
    (202, _pty_verdict("deferred", "pending", delivered=False, deferred=True), r"Queued", False),
    # #1744: said as plain "Sent"; the look for the agent taking it follows
    # (tests/e2e/chat/test_chat_live_refresh.py), and only its failure warns.
    (200, _pty_verdict("unverified", "unconfirmed", delivered=True), r"^\W*Sent$", False),
    (200, _pty_verdict("noop", "not_submitted", delivered=False), r"Not submitted", True),
]


def test_chat_composer_sends_to_full_control_session_with_honest_wording(
    authed_page: Page, base_url: str
) -> None:
    # #983: a full-control session sends from Chat through /input too, so the
    # verdict — the only feedback Chat has — reaches the toast verbatim in
    # meaning: a submit that was not sent never reads as a success. One page
    # load sends once per verdict; only the stubbed reply differs.
    captured: dict = {}
    calls: list = []
    _mock_sessions_list(authed_page, kind="pty")
    _mock_transcript(authed_page, calls)
    _mock_input(authed_page, captured, [(status, verdict) for status, verdict, _w, _e in _FULL_CONTROL_SENDS])

    authed_page.goto(f"{base_url}/", wait_until="domcontentloaded")
    _open_chat(authed_page)
    field = authed_page.locator(INPUT)
    expect(field).to_have_attribute("placeholder", "Message")
    expect(authed_page.locator("#chatNote")).to_be_hidden()
    expect(authed_page.locator(KEYS)).to_be_enabled()
    toast = authed_page.locator("#toast")

    for n, (_status, _verdict, wording, is_error) in enumerate(_FULL_CONTROL_SENDS, start=1):
        text = f"run the gate {n}"
        field.fill(text)
        authed_page.locator(SEND).click()
        expect(field).to_have_value("")
        wait_until(authed_page, lambda n=n: captured.get("calls") == n, f"send {n}")
        assert captured["body"] == {"data": text, "submit": True}
        expect(toast).to_have_text(re.compile(wording))
        if is_error:
            expect(toast).to_have_class(re.compile(r"\berror\b"))
        else:
            expect(toast).not_to_have_class(re.compile(r"\berror\b"))
    _wait_for_calls(authed_page, calls, 2)
    # #1050: the sent turns arrive through live refresh — forward-cursor
    # ticks — rather than the full page reload this used to do, so the pane
    # keeps its scroll position and open cards. Pinned as "exactly one page
    # load, and at least one tick after it" rather than a call count, which
    # a live view no longer has a fixed one of.
    pages = [u for u in calls if "after=" not in u]
    assert len(pages) == 1, f"a send reloaded the whole transcript: {calls}"
    assert any("after=" in u for u in calls), f"no live tick after the sends: {calls}"


def _open_chat_with_send_refused(page: Page, base_url: str) -> list:
    """Open the chat with the registry saying claude takes no console input.
    Returns the list every POST to ``/input`` is appended to."""

    def _agents(route):
        resp = route.fetch()
        data = resp.json()
        for a in data.get("agents", []):
            if a.get("id") == "claude":
                a["console_input"] = False
        route.fulfill(response=resp, json=data)

    page.route(re.compile(r".*/api/agents$"), _agents)
    posts: list = []
    page.on(
        "request",
        lambda req: posts.append(req.url)
        if req.method == "POST" and "/input" in req.url
        else None,
    )
    _mock_sessions_list(page)
    _mock_transcript(page, [])
    # Open only once the registry answered, so the gate reads the flag.
    with page.expect_response(re.compile(r".*/api/agents$")):
        page.goto(f"{base_url}/", wait_until="domcontentloaded")
    _open_chat(page)
    return posts


def test_chat_send_gate_stays_open_when_the_registry_is_unknown(
    authed_page: Page, base_url: str
) -> None:
    # The registry's console_input flag gates ➤ Send alone, never the whole
    # composer, and only an explicit false refuses (that case is
    # test_a_refused_send_answers_a_tap_instead_of_going_dead): when
    # /api/agents never lands the boot fallback carries no flag, and unknown
    # must not grey Send out — the session-host still refuses an unprobed
    # agent with its own 502.
    authed_page.route(re.compile(r".*/api/agents$"), lambda route: route.abort())
    _mock_sessions_list(authed_page)
    _mock_transcript(authed_page, [])
    authed_page.goto(f"{base_url}/", wait_until="domcontentloaded")
    _open_chat(authed_page)

    field = authed_page.locator(INPUT)
    expect(authed_page.locator(SEND)).to_be_enabled()
    expect(field).to_be_editable()
    field.fill("draft survives")
    expect(field).to_have_value("draft survives")


def _clear_toast(page: Page) -> None:
    """Empty the toast, so the next gesture's wording is read from its own
    toast and not from one still up from the gesture before."""
    page.locator("#toast").evaluate("el => { el.textContent = ''; }")


def test_a_refused_send_answers_a_tap_instead_of_going_dead(
    authed_page: Page, base_url: str
) -> None:
    # #1069: the refusal used to be a real `disabled` attribute. On iOS a
    # disabled button fires no tap event at all, so the reason could only
    # ever surface through `title` — a hover a phone does not have — and
    # Send read as simply broken: nothing sent, nothing said. It is
    # aria-disabled now — the convention the Board drawer's own actions
    # already state for an action a session can't take — so the tap lands
    # and says why. What this pins: the toast carries the reason, the draft
    # survives the tap, and nothing is POSTed to /input.
    posts = _open_chat_with_send_refused(authed_page, base_url)

    send = authed_page.locator(SEND)
    field = authed_page.locator(INPUT)
    # The registry's explicit false gates ➤ Send alone, with its reason; the
    # composer stays editable.
    expect(send).to_have_attribute("aria-disabled", "true")
    expect(send).not_to_have_attribute("disabled", re.compile(r".*"))
    expect(send).to_have_attribute("title", re.compile(r"No console input"))
    expect(field).to_be_editable()
    field.fill("why will you not send this")
    # force=True: Playwright's own actionability treats aria-disabled as not
    # enabled, but a finger has no actionability check — the same pattern
    # test_session_mode_toggle.py uses for the bar's disabled segments. On
    # pre-fix code the forced tap still delivers nothing, because a genuinely
    # `disabled` button suppresses activation in the browser itself: which is
    # the defect, not a quirk of the harness.
    send.click(force=True)

    expect(authed_page.locator("#toast")).to_have_text(re.compile(r"No console input"))
    expect(field).to_have_value("why will you not send this")
    assert posts == [], f"a refused Send still posted to /input: {posts}"

    # And it drops its accent fill for the shared button-disabled recipe — it
    # used to render identical to a working Send. Asserted against the ⌨ key,
    # disabled in the same grid for the same reason, so it holds either theme.
    expect(send).to_have_css(
        "background-color",
        stable_read(lambda: authed_page.locator(KEYS).evaluate(
            "el => getComputedStyle(el).backgroundColor"
        )),
    )

    # #1072: Ctrl+Enter routes through submit(), so the same gate holds it
    # exactly as it holds a tap: the reason is toasted, the draft survives,
    # and nothing reaches /input. A shortcut wired straight to the send would
    # have sailed past all three.
    _clear_toast(authed_page)
    field.fill("the shortcut must not sneak this through")
    field.press("Control+Enter")
    expect(authed_page.locator("#toast")).to_have_text(re.compile(r"No console input"))
    expect(field).to_have_value("the shortcut must not sneak this through")
    assert posts == [], f"the shortcut bypassed the send gate: {posts}"


def test_detached_chat_attach_uploads_inline_and_sends_the_path(
    authed_page: Page, base_url: str, launched_pty_session: str
) -> None:
    # The upload goes to the real (disposable) session-host's inline route;
    # the list presents the session as detached, and /input is stubbed so
    # nothing is typed into the live PTY. Inline storage never writes to the
    # session, which is what makes attach work for a detached one.
    sid = launched_pty_session
    captured: dict = {}
    calls: list = []
    uploads: list = []
    _mock_sessions_list(authed_page, sid=sid, kind="remote")
    _mock_transcript(authed_page, calls, sid=sid)
    _mock_input(authed_page, captured, [(200, _UNCONFIRMED_DETACHED)], sid=sid)
    authed_page.on(
        "request",
        lambda req: uploads.append(req.url) if "/image" in req.url else None,
    )

    authed_page.goto(f"{base_url}/", wait_until="domcontentloaded")
    _open_chat(authed_page, sid)
    authed_page.locator(ATTACH_INPUT).set_input_files(
        files=[{"name": "e2e-stub-detached.png", "mimeType": "image/png", "buffer": _PNG_1x1}]
    )
    field = authed_page.locator(INPUT)
    expect(field).to_have_value(_PATH_RE, timeout=10_000)
    assert uploads and all("inline=1" in u for u in uploads), uploads

    path = field.input_value()
    authed_page.locator(SEND).click()
    expect(field).to_have_value("")
    assert captured["body"] == {"data": path, "submit": True}
    expect(authed_page.locator("#toast")).to_contain_text("Sent, not confirmed")

    # #1206: a pasted image and a dropped file take the same path in Chat,
    # which has no terminal host to catch them. A paste that also carries
    # plain text stays a text paste: nothing is uploaded.
    assert not _paste_or_drop(authed_page, "paste", with_text=True)
    authed_page.wait_for_timeout(300)
    assert len(uploads) == 1 and field.input_value() == "", uploads
    assert _paste_or_drop(authed_page, "paste")
    expect(field).to_have_value(_PATH_RE, timeout=10_000)
    field.fill("")
    assert _paste_or_drop(authed_page, "drop")
    expect(field).to_have_value(_PATH_RE, timeout=10_000)
    assert len(uploads) == 3 and all("inline=1" in u for u in uploads), uploads


def _paste_or_drop(page: Page, kind: str, *, with_text: bool = False) -> bool:
    """Fire a synthetic paste on the Chat composer's textarea, or a drop on
    the composer, carrying the 1x1 PNG; return whether the page took it
    (defaultPrevented). The event's DataTransfer is defined on the event,
    since neither engine lets a page build a trusted clipboard event."""
    return page.evaluate(
        """([b64, kind, withText, composer]) => {
          const bytes = Uint8Array.from(atob(b64), c => c.charCodeAt(0));
          const dt = new DataTransfer();
          dt.items.add(new File([bytes], 'e2e-stub-' + kind + '.png', {type: 'image/png'}));
          if (withText) dt.setData('text/plain', 'copied text');
          const ev = new Event(kind, {bubbles: true, cancelable: true});
          Object.defineProperty(ev, kind === 'paste' ? 'clipboardData' : 'dataTransfer', {value: dt});
          const target = document.querySelector(
            kind === 'paste' ? composer + ' .composer-input' : composer);
          target.dispatchEvent(ev);
          return ev.defaultPrevented;
        }""",
        [base64.b64encode(_PNG_1x1).decode(), kind, with_text, COMPOSER],
    )


# --- #1072: Ctrl/Cmd+Enter sends from a desktop keyboard --------------------
#
# The composer had no key handler at all, so ➤ was the only way to deliver and
# the button's title ("Send (with Enter)") promised a shortcut nothing
# implemented. These pin the shape the issue asked for: a modifier gesture
# sends, the bare return key is untouched, and the shortcut is a second way to
# reach `submit()` rather than a second send path that could skip its gates.


def _assert_mod_enter_sends(page: Page, captured: dict) -> None:
    """Same modifier gesture, two keyboards: Ctrl on a PC, Cmd on a Mac, both
    sent from the page the tap sends already used (two sends in)."""
    field = page.locator(INPUT)

    # The tooltip discrepancy #1072 found: 'Send (with Enter)' described
    # behaviour no code had, on every surface. Chat opts into the shortcut,
    # so its title names it. The other half — a non-opted surface must not
    # claim a shortcut it doesn't have — is pinned on the terminal composer
    # in test_compose_bar.py, which already has that mount's harness.
    expect(page.locator(SEND)).to_have_attribute("title", "Send (Ctrl/Cmd+Enter)")

    # The half of #1072 that must NOT change. Multi-line prompts are the
    # normal case here, so the return key stays a newline — and on the
    # WebKit/iPhone projection this is the proof that the phone's on-screen
    # keyboard is untouched: the binding needs a Ctrl/Cmd the soft keyboard
    # has no key for, so its return key can never match the guard. That is
    # why the implementation is a plain modifier check and not a
    # touch-device sniff. Every /input is held in the page here, so a send
    # shows up as a held request before it can reach the route.
    field.fill("first line")
    field.press("Enter")
    field.type("second line")
    expect(field).to_have_value("first line\nsecond line")
    assert page.evaluate("() => window.__heldInput.length") == 0, "a bare Enter sent the draft"
    assert captured["calls"] == 2, f"a bare Enter sent the draft: {captured}"

    for n, modifier in enumerate(("Control", "Meta"), start=3):
        _clear_toast(page)
        text = f"sent from the keyboard with {modifier}"
        field.fill(text)
        field.press(f"{modifier}+Enter")
        _release_input(page)

        # Delivered through the same /input route as a tap, and the draft clears.
        expect(field).to_have_value("")
        wait_until(page, lambda n=n: captured.get("calls") == n, f"{modifier}+Enter send")
        assert captured["body"] == {"data": text, "submit": True}
        expect(page.locator("#toast")).to_contain_text("Sent, not confirmed")

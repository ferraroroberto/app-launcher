"""Shared mocks for the Board chief tests: the chief and worker cards, the plan and its questions, uploads and voice."""

from __future__ import annotations

import base64
import copy
import json as _json
import re
from datetime import datetime, timezone

from playwright.sync_api import Locator, Page, expect

from src.chief.planning import answers as chief_answers
from src.chief.planning import plan as chief_plan
from tests.e2e._audio_mock import RECORDER_BASE_JS
from tests.e2e._geometry import apply_matrix_leg, effective_rect
from tests.e2e._layout_lint import lint_layout
from tests.e2e.board._support import _open_board  # noqa: F401  (re-exported to the chief tests)

_CHIEF_CARD = {
    "session_id": "s-chief", "kind": "pty", "agent": "claude",
    "label": "chief", "project_dir": "E:/automation/fleet-config",
    "name": "chief", "alive": True, "started_at": "2026-07-18T06:00:00Z",
    "live_title": "", "prompt_title": "", "manual_title": "chief",
    "project": "fleet-config", "status": "idle", "age_seconds": 60,
}


_WORKER_CARD = {
    "session_id": "s-work", "kind": "pty", "agent": "claude",
    "project_dir": "E:/automation/life-os", "name": "life-os",
    "alive": True, "started_at": "2026-07-18T06:30:00Z",
    "live_title": "weekly recap", "prompt_title": "",
    "project": "life-os", "status": "working", "age_seconds": 240,
}


_BOARD_BASE = {
    "generated_at": "2026-07-18T07:00:00Z",
    "columns": {
        "backlog": [], "claude_turn": [], "your_turn": [], "other": [],
        "done": [],
    },
    "github": {"fetched_at": "2026-07-18T06:59:00Z", "error": None},
    "sessions_state": {"available": True, "stale": False,
                       "updated_at": "2026-07-18T06:59:30Z"},
}


_CHIEF_EXCHANGE = {
    "available": True,
    "source": "native",
    "reason": None,
    "user": {"text": "what's open in app-launcher?",
             "timestamp": "2026-07-18T07:01:00Z"},
    "assistant": {"text": "6 open issues. Smallest is #229 — start it?",
                  "timestamp": "2026-07-18T07:01:30Z"},
}


def _board_payload(*, with_chief: bool) -> dict:
    payload = copy.deepcopy(_BOARD_BASE)
    if with_chief:
        payload["columns"]["claude_turn"] = [copy.deepcopy(_CHIEF_CARD)]
    payload["columns"]["claude_turn"].append(copy.deepcopy(_WORKER_CARD))
    # Stamp gh fresh at real-clock time so tab open never auto-refreshes.
    payload["github"]["fetched_at"] = datetime.now(timezone.utc).isoformat(
        timespec="seconds").replace("+00:00", "Z")
    return payload


def _mock_board(page: Page, payload: dict) -> None:
    body = _json.dumps(payload)
    page.route(
        re.compile(r".*/api/board(?:\?.*)?$"),
        lambda route: route.fulfill(
            status=200, content_type="application/json", body=body,
        ),
    )
    _mock_board_side_routes(page)


_PLAN = {
    "state": "ok", "updated_at": "", "lanes": [], "waiting_on_roberto": [],
    "queue": [{"repo": "app-launcher", "ref": "#1279", "title": "chief's plan card",
               "status": "building", "note": ""}],
}


def _show_managed_sessions(route) -> None:
    """GET /api/config with ``hide_channel_sessions`` off; writes pass through."""
    if route.request.method != "GET":
        route.continue_()
        return
    resp = route.fetch()
    body = resp.json()
    body["hide_channel_sessions"] = False
    route.fulfill(response=resp, json=body)


def _mock_board_side_routes(page: Page) -> None:
    """Everything _mock_board stubs besides /api/board itself, for a test
    that serves a payload it changes mid-test."""
    # These tests drive the chief's card, so the managed-session filter that
    # hides it from the Board by default is switched off for them.
    page.route(re.compile(r".*/api/config$"), _show_managed_sessions)
    # The chief's plan (#1279), which rides the Board poll.
    page.route(
        re.compile(r".*/api/board/chief-plan$"),
        lambda route: route.fulfill(
            status=200, content_type="application/json", body=_json.dumps(_PLAN),
        ),
    )
    # The journal card's read and its last-look stamp: an empty journal, and
    # a stamp that never reaches the webapp's own store.
    page.route(
        re.compile(r".*/api/board/chief-journal$"),
        lambda route: route.fulfill(json={"state": "empty"}),
    )
    page.route(
        re.compile(r".*/api/board/chief/journal/looked$"),
        lambda route: route.fulfill(json={"last_look": "2026-07-18T07:00:00Z"}),
    )
    # The answer sheet's answered marks (#1487): recorded as sent, never
    # reaching the webapp's own store.
    page.route(
        re.compile(r".*/api/board/chief/answered$"),
        lambda route: route.fulfill(json={
            "recorded": True,
            "updated_at": route.request.post_data_json["updated_at"],
            "answered": route.request.post_data_json["ids"],
        }),
    )
    page.route(
        re.compile(r".*/api/board/github/refresh$"),
        lambda route: route.fulfill(
            status=200, content_type="application/json",
            body=_json.dumps({"fetched_at": datetime.now(timezone.utc).isoformat(
                timespec="seconds").replace("+00:00", "Z"), "error": None}),
        ),
    )
    # Boot-time git-status is git-subprocess-backed and lands whenever it
    # likes; a real response mid-interaction rebuilds the drawer DOM out
    # from under a click (#510/#512) — mock it deterministic.
    page.route(
        re.compile(r".*/api/claude-code/git-status$"),
        lambda route: route.fulfill(
            status=200, content_type="application/json",
            body=_json.dumps({"projects": []}),
        ),
    )


def _mock_exchange(page: Page, sid: str = "s-chief") -> None:
    page.route(
        re.compile(r".*/api/board/sessions/" + sid + r"/exchange.*"),
        lambda route: route.fulfill(
            status=200, content_type="application/json",
            body=_json.dumps(_CHIEF_EXCHANGE),
        ),
    )


def _mock_ensure(
    page: Page, captured: dict, *, spawned: bool = False,
    resumed: bool = False, resume_fallback_reason: str = "",
) -> None:
    def _capture(route):
        captured["method"] = route.request.method
        captured["body"] = route.request.post_data_json
        route.fulfill(
            status=200, content_type="application/json",
            body=_json.dumps({
                "session_id": "s-chief", "spawned": spawned,
                "resumed": resumed,
                "resume_fallback_reason": resume_fallback_reason,
            }),
        )
    page.route(re.compile(r".*/api/board/chief/ensure$"), _capture)


# ------------------------------------------- chief's answer sheet (#1295)

# The chief's questions as its plan writer records them (additive plan v1),
# served as the real reader (src/chief/planning/plan.py) makes of them: one full
# single-select, one multi-select with no ref whose recommendation marks no
# option, one old-style text-only item.
_QUESTIONS = [
    {"id": "q-plans", "text": "Approve the plans", "ref": "fleet-config#959", "repo": "fleet-config",
     "question": "Approve the four plans?", "detail": "Each plan ships as its own PR.",
     "recommendation": "Yes: all four are small and independent.",
     "options": [
         {"label": "Yes, all four", "description": "Ship them in order", "recommended": True},
         {"label": "Only the first"},
         {"label": "Hold them"},
     ]},
    {"id": "q-days", "text": "Which days?", "repo": "life-os", "question": "Which days work?",
     "multi": True, "recommendation": "Mon and Wed suit the gym.",
     "options": [{"label": "Mon"}, {"label": "Wed"}, {"label": "Fri"}]},
    {"text": "Remember the last tab?", "ref": "app-launcher#1131"},
]


def _plan_with(tmp_path, waiting: list, updated_at: str = "2026-09-27T09:00:00Z") -> dict:
    f = tmp_path / "chief-plan.json"
    f.write_text(_json.dumps({
        "version": 1, "updated_at": updated_at, "lanes": [],
        "queue": [{"repo": "app-launcher", "ref": "#1295", "title": "answer sheet", "status": "building"}],
        "waiting_on_roberto": waiting,
    }), encoding="utf-8")
    return chief_plan.read_chief_plan(f, "octo")


def _route_plan_from(page: Page, current: dict) -> None:
    """Serve ``current["plan"]`` from the chief-plan endpoint at request time
    (registered after _mock_board, so it wins over that helper's fixed plan)."""
    page.route(
        re.compile(r".*/api/board/chief-plan$"),
        lambda route: route.fulfill(
            status=200, content_type="application/json", body=_json.dumps(current["plan"]),
        ),
    )


# A 1x1 PNG, named `e2e-stub-...` for the conftest upload-leak check (#922).
_PNG_1x1 = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAAC0lEQVR42mNk"
    "YAAAAAYAAjCB0C8AAAAASUVORK5CYII="
)


_CHIEF_UPLOAD = "E:/automation/fleet-config/.launcher-tmp/e2e-stub-paste.png"


def _mock_chief_upload(page: Page) -> list:
    """Stub the chief session's attachment route, as Chat's composer uploads
    to its session's; return the requested URLs."""
    uploads: list = []

    def _capture(route):
        uploads.append(route.request.url)
        route.fulfill(
            status=200, content_type="application/json",
            body=_json.dumps({"path": _CHIEF_UPLOAD}),
        )

    page.route(re.compile(r".*/api/claude-code/sessions/s-chief/image(?:\?.*)?$"), _capture)
    return uploads


def _paste_image(page: Page, target: str) -> bool:
    """Fire a synthetic image paste on ``target``, as the Chat composer's
    #1206 test does; return whether the page took it (defaultPrevented)."""
    return page.evaluate(
        """([b64, target]) => {
          const bytes = Uint8Array.from(atob(b64), c => c.charCodeAt(0));
          const dt = new DataTransfer();
          dt.items.add(new File([bytes], 'e2e-stub-paste.png', {type: 'image/png'}));
          const ev = new Event('paste', {bubbles: true, cancelable: true});
          Object.defineProperty(ev, 'clipboardData', {value: dt});
          document.querySelector(target).dispatchEvent(ev);
          return ev.defaultPrevented;
        }""",
        [base64.b64encode(_PNG_1x1).decode(), target],
    )


def _capture_chief_input(
    page: Page, *, answers: list | None = None, failing: tuple = (), on_chief=None,
    keys: dict | None = None,
) -> list:
    """What the chief is told: a direct input, or an answer sheet's message.

    The sheet's Done goes to ``POST /api/board/answers``, stubbed here as the
    webapp answers it: every answer ``received`` at once. Each request's
    owner-check answers, keys dropped, go to ``answers``; the chief message is
    recorded as the webapp's worker types it, with the owner checks not in
    ``failing`` (refs) under their heading (the worker's own rule, pinned in
    tests/unit/board/test_answer_jobs.py), and handed to ``on_chief``. Each
    owner check's key goes to ``keys`` by its ref.
    """
    posts: list = []
    refs: dict = {}

    def _capture(route):
        posts.append(route.request.post_data_json)
        route.fulfill(
            status=200, content_type="application/json",
            body=_json.dumps({"ok": True, "bytes": 8, "submit": True}),
        )

    def _answers(route):
        body = route.request.post_data_json
        owner = body.get("owner") or []
        refs.update({a["key"]: a["ref"] for a in owner})
        if keys is not None:
            keys.update({a["ref"]: a["key"] for a in owner})
        if answers is not None:
            answers.append([{k: v for k, v in a.items() if k != "key"} for a in owner])
        jobs = [{"key": a["key"], "kind": "owner_check", "label": a["ref"]} for a in owner]
        chief = body.get("chief")
        if chief:
            jobs.append({"key": chief["key"], "kind": "chief_send", "label": "chief"})
            landed = [x["line"] for x in chief["owner_lines"] if refs.get(x["key"]) not in failing]
            parts = ([chief["head"]] if chief["head"] else []) + (
                [chief["owner_heading"], *landed] if landed else []
            ) + (["Also: " + chief["also"].strip()] if chief["also"].strip() else [])
            if parts:
                posts.append({"data": "\n".join(parts), "submit": True})
            if on_chief:
                on_chief(chief)
        now = datetime.now(timezone.utc).timestamp()
        route.fulfill(json={"jobs": [
            {**j, "state": "received", "reason": "", "detail": "", "attempts": 0,
             "created_at": now, "updated_at": now} for j in jobs
        ]})

    page.route(re.compile(r".*/api/claude-code/sessions/s-chief/input$"), _capture)
    page.route(re.compile(r".*/api/board/answers$"), _answers)
    return posts


def _expect_received(dialog: Locator, count: int) -> None:
    """After Done: the sheet stays open on one Received row per answer; close it."""
    rows = dialog.locator(".answer-job")
    expect(rows).to_have_count(count)
    expect(rows.first).to_contain_text("Received")
    dialog.locator("#chiefAnswersClose").click()
    expect(dialog).to_be_hidden()


def _route_voice(page: Page, on: bool, failing: list | None = None) -> None:
    """Serve /api/status with dictation switched ``on`` or off, whatever this
    box's voice-transcriber config says. While ``failing`` holds anything, a read fails."""
    def _status(route):
        if failing:
            route.fulfill(status=503, body="busy")
            return
        resp = route.fetch()
        body = resp.json()
        body["voice_dictation"] = on
        route.fulfill(response=resp, json=body)

    page.route(re.compile(r".*/api/status$"), _status)


class _SharedPlanServer:
    """The webapp's two plan routes for two pages at once (#1487): the plan
    as the real reader makes of a file, the answered marks in the real
    ``src/chief_answers`` store under ``tmp_path``. Both pages read and write
    this one state, as two devices on one launcher do; recording follows the
    route's rule (only while that is still the plan), which
    tests/unit/chief/test_chief_answers.py pins on the route itself."""

    def __init__(self, tmp_path, waiting: list) -> None:
        self.tmp_path = tmp_path
        self.waiting = waiting
        self.plan = _plan_with(tmp_path, waiting)
        self.store = tmp_path / "chief-answered.json"
        self.records: list = []

    def rewrite(self, updated_at: str) -> None:
        """The chief rewrites its plan: same questions, a new version."""
        self.plan = _plan_with(self.tmp_path, self.waiting, updated_at)

    def _answered(self) -> list:
        return chief_answers.read_answered(self.plan["updated_at"], self.store)

    def _serve_plan(self, route) -> None:
        route.fulfill(json={**self.plan, "answered": self._answered()})

    def _record(self, route) -> None:
        body = route.request.post_data_json
        self.records.append(body)
        recorded = body["updated_at"] == self.plan["updated_at"]
        if recorded:
            chief_answers.record_answered(body["updated_at"], body["ids"], self.store)
        route.fulfill(json={
            "recorded": recorded, "updated_at": self.plan["updated_at"],
            "answered": self._answered(),
        })

    def record_chief(self, chief: dict) -> None:
        """The webapp marks what a chief message answered once it is typed in."""
        body = {"updated_at": chief["plan_updated_at"], "ids": chief["answered_ids"]}
        self.records.append(body)
        if body["updated_at"] == self.plan["updated_at"]:
            chief_answers.record_answered(body["updated_at"], body["ids"], self.store)

    def route(self, page: Page) -> None:
        page.route(re.compile(r".*/api/board/chief-plan$"), self._serve_plan)
        page.route(re.compile(r".*/api/board/chief/answered$"), self._record)


# getUserMedia + a recorder that hands over one blob on stop, as
# test_voice_dictation.py's single-shot mock does.
_RECORDER_MOCK = """
(() => {
  // A property on `navigator` itself, not an assignment onto the engine's own
  // MediaDevices object: WebKit builds differ in whether that object is the one
  // the page sees later, and a stub that is not there is refused as "denied".
  const fakeDevices = Object.create(navigator.mediaDevices || Object.prototype);
  fakeDevices.getUserMedia = async () => ({ getTracks: () => [{ stop: () => {} }] });
  Object.defineProperty(navigator, 'mediaDevices', { configurable: true, get: () => fakeDevices });
""" + RECORDER_BASE_JS + """  FakeRecorder.isTypeSupported = () => true;
  window.MediaRecorder = FakeRecorder;
})()
"""


# A tap just inside the top and bottom edge of the 44px box has to reach the link.
_EDGES_HIT_JS = """(el, box) => [box.top + 1, box.bottom - 1].every(
  y => document.elementFromPoint((box.left + box.right) / 2, y) === el)"""


def _assert_ref_link_targets(page: Page, dialog: Locator) -> None:
    """#2682: each item head's issue link takes a thumb at phone width, in both
    themes: a 44px hit box that is really tappable and reaches no other control."""
    size = page.viewport_size
    theme_before = page.evaluate("document.documentElement.dataset.theme")
    others = "button:visible, input:visible, textarea:visible, a:visible:not(.chief-answer-ref)"
    for theme in ("light", "dark"):
        apply_matrix_leg(page, 390, theme)
        links = dialog.locator("a.chief-answer-ref")
        assert links.count(), "no issue link in the sheet"
        for link in links.all():
            link.evaluate("el => el.scrollIntoView({block: 'center'})")
            box = effective_rect(link).effective
            assert box.height >= 43.99 and box.width >= 43.99, f"{theme}: {box}"
            edges = {"top": box.top, "bottom": box.bottom, "left": box.left, "right": box.right}
            assert link.evaluate(_EDGES_HIT_JS, edges), f"{theme}: the 44px box is not tappable"
            for other in dialog.locator(others).all():
                o = effective_rect(other).effective
                apart = (o.bottom <= box.top or o.top >= box.bottom
                         or o.right <= box.left or o.left >= box.right)
                assert apart, f"{theme}: {box} overlaps {o}"
        flagged = [f.line() for f in lint_layout(page)
                   if f.kind == "tap-target" and "chief-answer-ref" in f.element]
        assert not flagged, flagged
    page.evaluate("t => { document.documentElement.dataset.theme = t; }", theme_before)
    page.set_viewport_size(size)

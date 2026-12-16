"""Chat question card dictation: each question in an agent's card has its own
mic, the Board answer sheet's (board/answer-item.js), and a take fills only
that question's field.

Run from the Board's Other-field dictation test, which has the same stubbed
recorder and transcription; this opens its own page in that test's signed-in
context, since the Chat pane runs on the fake clock from the first load."""

from __future__ import annotations

import json as _json
import re

from playwright.sync_api import Page, expect

from tests.e2e.board._chief_support import _RECORDER_MOCK, _route_voice
from tests.e2e.chat._support import _SID, _boot, _open_chat, _question, _tick
from tests.e2e.fixtures.waits import OVERLAY_OPEN_MS

_TWO = [
    {"question": "Which fix?", "header": "Fix", "multiSelect": False,
     "options": [{"label": "Await it", "description": ""}, {"label": "Retry it", "description": ""}]},
    {"question": "Which test?", "header": "Test", "multiSelect": False,
     "options": [{"label": "Unit", "description": ""}, {"label": "E2E", "description": ""}]},
]


def check_each_question_dictates_into_its_own_field(page: Page, base_url: str) -> None:
    """Claude Code's and Copilot's cards: one mic per question, a take lands
    in that question's field only, replaces its pick like typing, and rides
    Submit as the typed answer."""
    page.add_init_script(_RECORDER_MOCK)
    # The Board test this runs from left its tab remembered: start on Coding.
    page.add_init_script("localStorage.removeItem('app-launcher.tab')")
    _route_voice(page, True)
    page.route(re.compile(r".*/api/transcribe/sessions$"),
               lambda route: route.fulfill(status=503, body="nope"))
    page.route(re.compile(r".*/api/transcribe$"), lambda route: route.fulfill(
        status=200, content_type="application/json",
        body=_json.dumps({"transcript": "dictated reply", "language": "en"})))
    answers: list = []
    page.route(
        re.compile(r".*/api/claude-code/sessions/" + _SID + r"/answer$"),
        lambda route: (
            answers.append(route.request.post_data_json),
            route.fulfill(status=200, content_type="application/json",
                          body=_json.dumps({"ok": True, "delivered": "unconfirmed", "steps": 1})),
        ),
    )
    tr = _boot(page, base_url)
    _open_chat(page)
    # The card reads dictation availability when it renders: wait for the
    # status that turns it on (a sync predicate, as the Board test explains).
    page.evaluate("async () => { window.__e2eVoice = await import('/static/voice.js'); }")
    page.wait_for_function("() => window.__e2eVoice.voiceDictationAvailable()", timeout=15_000)

    tr.append(dict(_question("toolu_two", 300), questions=_TWO))
    _tick(page, tr)
    card = page.locator('#transcriptList .tr-ask-item[data-call-id="toolu_two"]')
    expect(card).to_have_attribute("data-mode", "live", timeout=OVERLAY_OPEN_MS)
    expect(card.locator(".tr-ask-mic")).to_have_count(2)
    first, second = (card.locator(f'.tr-ask-q[data-q="{i}"]') for i in (0, 1))
    second.locator(".tr-ask-opt").nth(0).click()
    expect(second.locator(".tr-ask-opt").nth(0)).to_have_attribute("aria-pressed", "true")

    mic = second.locator(".tr-ask-mic")
    mic.click()
    expect(mic).to_have_class(re.compile(r"\brecording\b"))
    mic.click()  # stop
    expect(second.locator(".tr-ask-input")).to_have_value(re.compile("dictated reply"))
    expect(first.locator(".tr-ask-input")).to_have_value("")
    # The take is the answer, as typing is: the pick is dropped.
    expect(second.locator('.tr-ask-opt[aria-pressed="true"]')).to_have_count(0)
    submit = card.locator(".tr-ask-submit")
    expect(submit).to_be_disabled()
    first.locator(".tr-ask-opt").nth(1).click()
    expect(submit).to_be_enabled()
    submit.click()
    expect(card).to_have_attribute("data-mode", "sent")
    assert answers == [{"tool_use_id": "toolu_two", "answers": [
        {"option": 2}, {"text": "dictated reply"},
    ]}], answers

    # Copilot's form: one question per field, each with its own mic.
    tr.append(dict(
        _question("call_form", 400), name="ask_user", ask_message="Plan lunch",
        questions=[
            {"question": "Dish", "header": "", "multiSelect": False,
             "options": [{"label": "Pizza", "description": ""}]},
            {"question": "Notes", "header": "", "multiSelect": False, "options": []},
        ],
    ))
    _tick(page, tr)
    form = page.locator('#transcriptList .tr-ask-item[data-call-id="call_form"]')
    expect(form.locator(".tr-ask-mic")).to_have_count(2, timeout=OVERLAY_OPEN_MS)

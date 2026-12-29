"""The chief's answer sheet: questions, Done, attachments and dictation."""

from __future__ import annotations

import json as _json
import re
import time

import pytest
from playwright.sync_api import Page, expect

from tests.e2e._contrast import contrast_ratio
from tests.e2e._surface import surface
from tests.e2e.board import _journal_support as journal
from tests.e2e.board._chief_support import (
    _CHIEF_UPLOAD,
    _QUESTIONS,
    _RECORDER_MOCK,
    _assert_ref_link_targets,
    _board_payload,
    _capture_chief_input,
    _expect_received,
    _mock_board,
    _mock_chief_upload,
    _mock_ensure,
    _open_board,
    _paste_image,
    _plan_with,
    _PNG_1x1,
    _route_plan_from,
    _route_voice,
)
from tests.e2e.chat._question_card_dictation import (
    check_each_question_dictates_into_its_own_field,
)
from tests.e2e.fixtures.ui import HeldUploads
from tests.e2e.fixtures.waits import stable_eval, stable_read

pytestmark = pytest.mark.smoke

# The shared questions with web addresses in them: a long unbroken one in a
# detail, beside markup and a non-http scheme, and one in a question line.
_PROPOSAL = "https://proposal.e2e.invalid/scored/" + "a" * 90
_DETAIL = f"Scores: {_PROPOSAL}. <b>not bold</b> javascript:alert(1)"
_LINKED_QUESTIONS = [
    _QUESTIONS[0],
    {**_QUESTIONS[1], "detail": _DETAIL},
    {**_QUESTIONS[2], "text": "Remember the last tab? http://tabs.e2e.invalid"},
]


def _assert_answer_sheet_questions(dialog, blocks):
    """Assert the sheet shows each question as specified; return first, second, the first's options and Anything else."""
    first = blocks.nth(0)
    expect(first.locator(".chief-answer-repo")).to_have_text("fleet-config")
    expect(first.locator("a.chief-answer-ref")).to_have_attribute(
        "href", "https://github.com/octo/fleet-config/issues/959")
    expect(first.locator(".tr-ask-question")).to_have_text("Approve the four plans?")
    expect(first.locator(".chief-answer-detail")).to_have_text("Each plan ships as its own PR.")
    # The recommended option says so itself: no separate block, no star.
    expect(first.locator(".chief-answer-rec")).to_have_count(0)
    expect(dialog.locator('use[href="#i-star"]')).to_have_count(0)
    options = first.locator(".tr-ask-opt")
    expect(options).to_have_count(3)
    expect(options.nth(0)).to_contain_text("Yes, all four (Recommended)")
    expect(options.nth(0)).to_contain_text("Ship them in order")
    # The recommended option starts picked (#2382), and only it.
    expect(first.locator('.tr-ask-opt[aria-pressed="true"]')).to_have_count(1)
    expect(options.nth(0)).to_have_attribute("aria-pressed", "true")

    second = blocks.nth(1)
    expect(second.locator(".chief-answer-ref")).to_have_count(0)
    expect(second.get_by_text("Pick any number")).to_be_visible()
    # No option carries the recommendation, so nothing is picked for it.
    expect(second.locator('.tr-ask-opt[aria-pressed="true"]')).to_have_count(0)
    # A recommendation no option carries stays, as one quiet line of text.
    rec = second.locator(".chief-answer-rec")
    expect(rec).to_have_text("Recommended: Mon and Wed suit the gym.")
    expect(rec).to_have_class(re.compile(r"\btr-ask-hint\b"))
    expect(rec.locator("svg")).to_have_count(0)

    third = blocks.nth(2)
    expect(third.locator(".tr-ask-question")).to_have_text(_LINKED_QUESTIONS[2]["text"])
    expect(third.locator(".tr-ask-opt")).to_have_count(0)
    expect(third.locator("a.chief-answer-ref")).to_have_attribute(
        "href", "https://github.com/octo/app-launcher/issues/1131")

    expect(dialog.locator(".tr-ask-input")).to_have_count(3)  # Other on every item
    # Text, mic, paperclip on every field, as Anything else has. Dictation is off here
    # (voice-transcriber unconfigured): each mic is greyed with the one reason, never left out.
    for i in range(3):
        kinds = blocks.nth(i).locator(".tr-ask-other > *").evaluate_all(
            "els => els.slice(0, 3).map(e => ['tr-ask-input', 'tr-ask-mic', 'tr-ask-attach'].find(c => e.classList.contains(c)))")
        assert kinds == ["tr-ask-input", "tr-ask-mic", "tr-ask-attach"], kinds
    mics = dialog.locator(".tr-ask-mic, .composer-mic")
    expect(mics).to_have_count(4)
    reasons = set(mics.evaluate_all("els => els.map(e => e.getAttribute('aria-disabled') + ' ' + e.title)"))
    assert len(reasons) == 1 and reasons.pop().startswith(("true Dictation unavailable", "true This browser")), "every mic says why it is off"
    expect(third.locator(".tr-ask-input")).to_have_attribute("placeholder", "Your answer")
    # Anything else is the shared composer Chat and Terminal mount: its mic
    # and image controls, but not its Send (Done is the one send) or keys.
    also = dialog.locator("#chiefAnswersAlso")
    expect(also).to_have_class(re.compile(r"\bcomposer\b"))
    expect(also.locator(".composer-input")).to_be_visible()
    expect(also.locator(".composer-mic")).to_be_visible()
    expect(also.locator(".composer-image")).to_be_visible()
    expect(also.locator(".composer-send")).to_be_hidden()
    expect(also.locator(".composer-keys")).to_be_hidden()
    return first, second, options, also


def _assert_option_description_readable(page: Page, option) -> None:
    """The recommended option's description holds 4.5:1 in both themes, on the
    picked tint and unpicked (WCAG 1.4.3); leaves it picked, in light."""
    for theme in ("dark", "light"):
        page.emulate_media(color_scheme=theme)
        page.evaluate("t => { document.documentElement.dataset.theme = t; }", theme)
        for pressed in ("true", "false"):
            expect(option).to_have_attribute("aria-pressed", pressed)
            ratio = stable_read(lambda: contrast_ratio(option.locator(".tr-ask-desc")))
            assert ratio >= 4.5, f"{theme}, pressed={pressed}: description at {ratio:.2f}:1"
            option.click()


def _assert_prepick_is_an_answer(dialog, options):
    """Assert the pre-picked recommendation readies Done and the sheet says so,
    then that tapping it off leaves Done waiting with its reason; return Done."""
    done = dialog.locator("#chiefAnswersDone")
    expect(done).to_be_enabled()
    expect(done).to_have_text("Send")
    expect(dialog.locator("#chiefAnswersNote")).to_be_hidden()
    expect(dialog.locator("#chiefAnswersDefaults")).to_be_visible()
    options.nth(0).click()
    expect(options.nth(0)).to_have_attribute("aria-pressed", "false")
    expect(done).to_be_disabled()
    expect(dialog.locator("#chiefAnswersNote")).to_contain_text("Pick or type an answer first")
    return done


def _assert_sheet_fits_viewport(page: Page, dialog) -> None:
    """Assert the sheet is full-screen at phone width and a centred dialog on desktop."""
    viewport = page.viewport_size
    box = dialog.bounding_box()
    assert box, "answer sheet not laid out"
    if viewport["width"] <= 520:
        assert abs(box["width"] - viewport["width"]) < 2 and box["height"] >= viewport["height"] - 2, (
            f"phone sheet should be full-screen: {box} vs {viewport}")
    else:
        assert box["width"] <= 440, f"desktop sheet should stay a centred dialog: {box}"


# Header and defaults geometry against the scrolling dialog: the title row's
# distance below the dialog's top edge, and whether the defaults line and
# Clear all have scrolled out above it.
_PINNED_GEOMETRY = """dialog => {
  const top = dialog.getBoundingClientRect().top;
  const rect = (sel) => dialog.querySelector(sel).getBoundingClientRect();
  const header = rect(".detail-header");
  return {
    scrollTop: dialog.scrollTop,
    headerTop: header.top - top,
    closeInHeader: rect("#chiefAnswersClose").bottom <= header.bottom + 1,
    defaultsAbove: rect("#chiefAnswersDefaults").bottom <= header.top + 1,
    picksAbove: rect("#chiefAnswersPicks").bottom <= header.top + 1,
    sendBottomGap: dialog.getBoundingClientRect().bottom - rect("#chiefAnswersDone").bottom,
  };
}"""


def _assert_title_and_close_stay_pinned(page: Page, dialog) -> None:
    """#3269: on a short window the title and X stay at the top of the sheet
    while the defaults line and Clear all scroll away, and Send stays pinned."""
    original = page.viewport_size
    page.set_viewport_size({"width": original["width"], "height": 420})
    try:
        dialog.evaluate("d => { d.scrollTop = 0; }")
        expect(dialog.locator("#chiefAnswersPicks")).to_be_in_viewport()
        at_rest = stable_eval(dialog, _PINNED_GEOMETRY)
        assert at_rest["scrollTop"] == 0 and not at_rest["defaultsAbove"], at_rest
        dialog.evaluate("d => { d.scrollTop = d.scrollHeight; }")
        scrolled = stable_eval(dialog, _PINNED_GEOMETRY)
        assert scrolled["scrollTop"] > 50, f"the sheet did not scroll: {scrolled}"
        assert abs(scrolled["headerTop"]) <= 1, f"title row left the top: {scrolled}"
        assert scrolled["closeInHeader"], scrolled
        assert scrolled["defaultsAbove"] and scrolled["picksAbove"], scrolled
        assert -1 <= scrolled["sendBottomGap"] < 40, scrolled
        expect(dialog.locator("#chiefAnswersTitleText")).to_be_in_viewport()
        dialog.evaluate("d => { d.scrollTop = 0; }")
    finally:
        page.set_viewport_size(original)


def _assert_urls_are_tappable_links(page: Page, dialog) -> None:
    """Assert, at phone width, that only the http(s) addresses are links, the
    rest of the text is shown as written, and a tap opens a new tab."""
    projection = page.viewport_size
    page.set_viewport_size({"width": 390, "height": 844})
    detail = dialog.locator(".chief-answer").nth(1).locator(".chief-answer-detail")
    expect(detail).to_have_text(_DETAIL)
    expect(detail.locator("b")).to_have_count(0)
    link = detail.locator("a")
    expect(link).to_have_count(1)  # javascript: stays text
    expect(link).to_have_attribute("href", _PROPOSAL)  # the full stop is not part of it
    expect(dialog.locator(".tr-ask-question a")).to_have_attribute("href", "http://tabs.e2e.invalid")
    overflow = stable_eval(dialog.locator(".chief-answers-list"), "el => el.scrollWidth - el.clientWidth")
    assert overflow <= 0, f"a long address scrolls the sheet sideways by {overflow}px"

    pattern = "https://proposal.e2e.invalid/**"
    page.context.route(pattern, lambda route: route.fulfill(content_type="text/html", body="scored"))
    try:
        with page.expect_popup() as popup:
            link.click()
        expect(popup.value).to_have_url(_PROPOSAL)
        popup.value.close()
    finally:
        page.context.unroute(pattern)
    expect(dialog).to_be_visible()
    page.set_viewport_size(projection)


def _assert_chief_plan_rows_marked_answered(page: Page) -> None:
    """Assert the plan marks the two answered questions and leaves the skipped one."""
    rows = page.locator("#boardChiefPlan li.board-plan-waiting")
    expect(rows.nth(0)).to_contain_text("answered, waiting for the chief")
    expect(rows.nth(1)).to_contain_text("answered, waiting for the chief")
    expect(rows.nth(2)).not_to_contain_text("answered")


@pytest.mark.iphone
def test_answer_sheet_renders_questions_and_done_sends_one_message(
    authed_page: Page, base_url: str, tmp_path
) -> None:
    """#1295: the sheet shows each question in file order (repo, linked ref,
    question, detail, the options with the recommended one labelled and
    already picked, Other on every item, an old text-only item as a free-text
    question) plus Anything else. The recommendation is no card and no star:
    the labelled option carries it, and an item whose recommendation marks
    no option keeps it as one quiet line. Anything else is the shared
    composer (mic + image, no Send of its own), and a pasted image uploads to
    the chief's session and rides the message as its path, as a Chat send
    carries it. Done hands the webapp exactly one message, composed from
    every answer, to type into the running chief; the sheet shows its
    Received row at once, a toast says so, and the card marks what this
    viewer answered. A web address in a
    question or its detail is a link that opens in a new tab. The title and X
    stay pinned while the sheet scrolls (#3269)."""
    _mock_board(authed_page, _board_payload(with_chief=True))
    _route_plan_from(authed_page, {"plan": _plan_with(tmp_path, _LINKED_QUESTIONS)})
    ensured: dict = {}
    _mock_ensure(authed_page, ensured)
    posts = _capture_chief_input(authed_page)
    uploads = _mock_chief_upload(authed_page)
    _route_voice(authed_page, False)
    served_journal, journal_stamps = journal.serve_journal(authed_page)
    with authed_page.expect_response(re.compile(r".*/api/status$")):
        _open_board(authed_page, base_url)
    journal.assert_new_entries_without_a_clear_button(authed_page)

    authed_page.locator("#boardChiefPlan .board-plan-answer").click()
    dialog = authed_page.locator("#chiefAnswersDialog")
    expect(dialog).to_be_visible()
    blocks = dialog.locator(".chief-answer")
    expect(blocks).to_have_count(3)
    surface(authed_page, "board.answer-sheet")

    first, second, options, also = _assert_answer_sheet_questions(dialog, blocks)

    _assert_option_description_readable(authed_page, options.nth(0))
    done = _assert_prepick_is_an_answer(dialog, options)

    # Single-select: typing Other then tapping an option keeps only the pick.
    first.locator(".tr-ask-input").fill("maybe later")
    options.nth(0).click()
    expect(options.nth(0)).to_have_attribute("aria-pressed", "true")
    expect(first.locator(".tr-ask-input")).to_have_value("")
    # Multi-select: any number of picks, plus Other.
    second.locator(".tr-ask-opt").nth(0).click()
    second.locator(".tr-ask-opt").nth(1).click()
    second.locator(".tr-ask-input").fill("not   Friday")
    # The third is skipped.
    also_text = also.locator(".composer-input")
    also_text.fill("ship it tonight")
    expect(done).to_be_enabled()
    # A pasted image uploads to the chief's session, and its path lands in
    # the box as its own paragraph, exactly as the Chat composer appends it.
    assert _paste_image(authed_page, "#chiefAnswersAlso .composer-input")
    expect(also_text).to_have_value("ship it tonight\n\n" + _CHIEF_UPLOAD)
    assert len(uploads) == 1 and "inline=1" in uploads[0], uploads

    _assert_sheet_fits_viewport(authed_page, dialog)
    _assert_ref_link_targets(authed_page, dialog)
    _assert_urls_are_tappable_links(authed_page, dialog)
    _assert_title_and_close_stay_pinned(authed_page, dialog)

    done.click()
    expect(authed_page.locator("#toast")).to_contain_text("Received")
    _expect_received(dialog, 1)
    # #1351: answers keep the live chief that asked: the page never ensures
    # (so never restarts) it, the webapp types into the running one.
    assert ensured == {}, "answers must never ensure or restart the chief"
    assert posts == [{
        "data": (
            "Answers from the Board (2 of 3):\n"
            "1. [fleet-config#959] Approve the four plans? → Yes, all four (recommended) {id: q-plans}\n"
            "2. [skill-repo] Which days work? → Mon, Wed; Other: not Friday {id: q-days}\n"
            "Skipped: 3\n"
            "Also: ship it tonight\n\n" + _CHIEF_UPLOAD
        ),
        "submit": True,
    }], posts

    _assert_chief_plan_rows_marked_answered(authed_page)
    # Answering is a look at the Board: the journal's new entries are now seen.
    journal.assert_a_look_quiets_the_card(authed_page, journal_stamps)
    journal.assert_autopilot_entries_wear_an_auto_chip(authed_page, base_url, served_journal)
    journal.assert_unreadable_then_missing(authed_page, base_url, served_journal)


def test_answer_sheet_with_no_chief_disables_done_and_says_why_an_attachment_failed(
    authed_page: Page, base_url: str, tmp_path
) -> None:
    """The answer sheet with no chief running (#1515 merged two tests that
    shared this boot and sheet open; no tap or layout is measured, so it runs
    on Chromium only).

    #1295: with no chief running there is nobody to send to — Done is
    disabled with a plain note, answers typed or not, and nothing is sent.

    #1354: with no chief there is no session to store an attachment on; the
    summary toast says so instead of a silent nothing."""
    _mock_board(authed_page, _board_payload(with_chief=False))
    _route_plan_from(authed_page, {"plan": _plan_with(tmp_path, _QUESTIONS)})
    posts = _capture_chief_input(authed_page)
    _open_board(authed_page, base_url)

    authed_page.locator("#boardChiefPlan .board-plan-answer").click()
    dialog = authed_page.locator("#chiefAnswersDialog")
    dialog.locator(".chief-answer").nth(2).locator(".tr-ask-input").fill("yes")
    expect(dialog.locator("#chiefAnswersDone")).to_be_disabled()
    expect(dialog.locator("#chiefAnswersNote")).to_have_text("Chief not running.")

    also = dialog.locator("#chiefAnswersAlso")
    also.locator(".composer-attach-input").set_input_files(files=[
        {"name": "e2e-stub-a.png", "mimeType": "image/png", "buffer": _PNG_1x1},
    ])
    expect(authed_page.locator("#toast")).to_have_text(
        "Uploaded 0 of 1 — 1 failed: e2e-stub-a.png (the chief is not running)")
    expect(also.locator(".composer-input")).to_have_value("")

    dialog.locator("#chiefAnswersClose").click()
    expect(dialog).to_be_hidden()
    assert posts == []


@pytest.mark.iphone
def test_answer_sheet_attach_shows_progress_and_names_a_failure(
    authed_page: Page, base_url: str, tmp_path
) -> None:
    """#1354: the answer sheet's field composer is the same composer.js, so a
    multi-file pick there shows "Uploading N of M" too, and a failed file is
    named in the one summary toast."""
    _mock_board(authed_page, _board_payload(with_chief=True))
    _route_plan_from(authed_page, {"plan": _plan_with(tmp_path, _QUESTIONS)})
    held = HeldUploads(authed_page, re.compile(r".*/api/claude-code/sessions/s-chief/image(?:\?.*)?$"))
    _open_board(authed_page, base_url)

    authed_page.locator("#boardChiefPlan .board-plan-answer").click()
    dialog = authed_page.locator("#chiefAnswersDialog")
    expect(dialog).to_be_visible()
    also = dialog.locator("#chiefAnswersAlso")
    also.locator(".composer-attach-input").set_input_files(files=[
        {"name": "e2e-stub-a.png", "mimeType": "image/png", "buffer": _PNG_1x1},
        {"name": "e2e-stub-b.png", "mimeType": "image/png", "buffer": _PNG_1x1},
    ])
    held.wait_for(1)
    expect(also.locator(".composer-upload-status")).to_have_text("Uploading 1 of 2 · e2e-stub-a.png")
    expect(also.locator(".composer-image .composer-upload-count")).to_have_text("1/2")
    held.ok(0, _CHIEF_UPLOAD)
    held.wait_for(2)
    held.fail(1, "file exceeds 12 MB")

    expect(also.locator(".composer-upload-status")).to_be_hidden()
    expect(authed_page.locator("#toast")).to_have_text(
        "Uploaded 1 of 2 — 1 failed: e2e-stub-b.png (file exceeds 12 MB)")
    expect(also.locator(".composer-input")).to_have_value(_CHIEF_UPLOAD)


@pytest.mark.iphone
def test_answer_sheet_busy_image_tap_cancels_the_upload(
    authed_page: Page, base_url: str, tmp_path
) -> None:
    """#1413: the chief's composer cancels a hung upload as the session
    composer does — a tap on the busy image button aborts it and drops the
    rest of the pick, and the next pick reaches the chief without a reload."""
    _mock_board(authed_page, _board_payload(with_chief=True))
    _route_plan_from(authed_page, {"plan": _plan_with(tmp_path, _QUESTIONS)})
    held = HeldUploads(authed_page, re.compile(r".*/api/claude-code/sessions/s-chief/image(?:\?.*)?$"))
    _open_board(authed_page, base_url)

    authed_page.locator("#boardChiefPlan .board-plan-answer").click()
    also = authed_page.locator("#chiefAnswersDialog #chiefAnswersAlso")
    also.locator(".composer-attach-input").set_input_files(files=[
        {"name": "e2e-stub-a.png", "mimeType": "image/png", "buffer": _PNG_1x1},
        {"name": "e2e-stub-b.png", "mimeType": "image/png", "buffer": _PNG_1x1},
    ])
    held.wait_for(1)
    image = also.locator(".composer-image")
    expect(image).to_have_attribute("aria-label", "Cancel upload")

    image.click()

    expect(authed_page.locator("#toast")).to_have_text("Upload cancelled")
    expect(image).not_to_have_attribute("aria-busy", "true")
    expect(also.locator(".composer-upload-status")).to_be_hidden()
    expect(also.locator(".composer-input")).to_have_value("")
    expect(authed_page.locator("#chiefAnswersDialog")).to_be_visible()
    assert held.count == 1, "the dropped file must never be requested"

    also.locator(".composer-attach-input").set_input_files(files=[
        {"name": "e2e-stub-c.png", "mimeType": "image/png", "buffer": _PNG_1x1},
    ])
    held.wait_for(2)
    held.ok(1, _CHIEF_UPLOAD)
    expect(also.locator(".composer-input")).to_have_value(_CHIEF_UPLOAD)


@pytest.mark.iphone
def test_answer_sheet_other_fields_dictate_into_the_draft(
    authed_page: Page, base_url: str, tmp_path
) -> None:
    """#1450: with dictation available every Other field has its own mic (the
    chat bar's recorder, stubbed), at the 44px floor and inside the sheet at
    phone width. A take lands in that item's field for review, drops a
    single-select pick as typing does, can be edited, and rides Done as
    "Other: ..." exactly like typed text. Tapping an option still clears Other."""
    authed_page.add_init_script(_RECORDER_MOCK)

    failing = [True]
    _route_voice(authed_page, True, failing)
    authed_page.route(
        re.compile(r".*/api/transcribe/sessions$"),
        lambda route: route.fulfill(status=503, body="nope"),
    )
    authed_page.route(
        re.compile(r".*/api/transcribe$"),
        lambda route: route.fulfill(
            status=200, content_type="application/json",
            body=_json.dumps({"transcript": "dictated reply", "language": "en"}),
        ),
    )
    _mock_board(authed_page, _board_payload(with_chief=True))
    _route_plan_from(authed_page, {"plan": _plan_with(tmp_path, _QUESTIONS)})
    _mock_ensure(authed_page, {})
    posts = _capture_chief_input(authed_page)
    with authed_page.expect_response(re.compile(r".*/api/status$")):
        _open_board(authed_page, base_url)
    # The page's one boot read of the status failed: opening the sheet reads it
    # again, so its mics come back without a reload.
    failing.clear()

    authed_page.locator("#boardChiefPlan .board-plan-answer").click()
    dialog = authed_page.locator("#chiefAnswersDialog")
    expect(dialog).to_be_visible()
    blocks = dialog.locator(".chief-answer")
    expect(blocks).to_have_count(3)
    mics = dialog.locator(".tr-ask-mic")
    expect(mics).to_have_count(3)  # one beside every Other field
    expect(mics.nth(0)).to_be_enabled()

    for i in range(3):
        box = stable_read(mics.nth(i).bounding_box)
        assert box and box["width"] >= 44 and box["height"] >= 44, f"mic {i} under 44px: {box}"
    overflow = stable_eval(
        dialog, "el => el.scrollWidth - el.clientWidth")
    assert overflow <= 0, f"the sheet scrolls sideways by {overflow}px"
    for i in range(3):
        field = blocks.nth(i).locator(".tr-ask-input")
        fbox = stable_read(field.bounding_box)
        mbox = stable_read(mics.nth(i).bounding_box)
        assert fbox and mbox and fbox["x"] + fbox["width"] <= mbox["x"] + 1, (
            f"item {i}: the field and its mic overlap: {fbox} {mbox}")

    # Single-select: the pre-picked recommendation, then a take into Other,
    # which replaces the pick.
    first = blocks.nth(0)
    expect(first.locator(".tr-ask-opt").nth(0)).to_have_attribute("aria-pressed", "true")
    mics.nth(0).click()
    expect(mics.nth(0)).to_have_class(re.compile(r"\brecording\b"))
    mics.nth(0).click()  # stop
    expect(first.locator(".tr-ask-input")).to_have_value(re.compile("dictated reply"))
    expect(first.locator('.tr-ask-opt[aria-pressed="true"]')).to_have_count(0)
    # Tapping an option clears Other, as it does for typed text.
    first.locator(".tr-ask-opt").nth(1).click()
    expect(first.locator(".tr-ask-input")).to_have_value("")

    # Multi-select: a pick and a take coexist; the transcript is editable.
    second = blocks.nth(1)
    second.locator(".tr-ask-opt").nth(0).click()
    mics.nth(1).click()
    mics.nth(1).click()
    other = second.locator(".tr-ask-input")
    expect(other).to_have_value(re.compile("dictated reply"))
    expect(second.locator('.tr-ask-opt[aria-pressed="true"]')).to_have_count(1)
    other.fill("dictated reply, edited")

    done = dialog.locator("#chiefAnswersDone")
    expect(done).to_be_enabled()
    done.click()
    expect(authed_page.locator("#toast")).to_contain_text("Received")
    assert posts == [{
        "data": (
            "Answers from the Board (2 of 3):\n"
            "1. [fleet-config#959] Approve the four plans? → Only the first {id: q-plans}\n"
            "2. [skill-repo] Which days work? → Mon; Other: dictated reply, edited {id: q-days}\n"
            "Skipped: 3"
        ),
        "submit": True,
    }], posts

    # The same mic answers an agent's question in Chat, one per question.
    chat = authed_page.context.new_page()
    try:
        check_each_question_dictates_into_its_own_field(chat, base_url)
    finally:
        chat.close()


# One question beyond the shared ones: a multi-select with two recommended options.
_WITH_MULTI = _QUESTIONS + [
    {"id": "q-multi", "text": "Which apps?", "question": "Which apps?", "multi": True,
     "options": [{"label": "A", "recommended": True}, {"label": "B"},
                 {"label": "C", "recommended": True}]},
]


def open_sheet_with_answer(page: Page, base_url: str, tmp_path, length: int | None) -> None:
    """Open the answer sheet and, given *length*, type that many characters into the first Other field."""
    _mock_board(page, _board_payload(with_chief=True))
    _route_plan_from(page, {"plan": _plan_with(tmp_path, _WITH_MULTI)})
    _route_voice(page, False)
    with page.expect_response(re.compile(r".*/api/status$")):
        _open_board(page, base_url)
    page.locator("#boardChiefPlan .board-plan-answer").click()
    if length is None:
        return
    field = page.locator("#chiefAnswersDialog .chief-answer").nth(0).locator(".tr-ask-input")
    field.fill(("word " * (length // 5 + 1))[:length].strip() + "x")


def _assert_picks_toggle_round_trip(dialog) -> None:
    """Clear all empties every pick and holds Done; Pick all recommended brings the pre-picks back."""
    toggle = dialog.locator("#chiefAnswersPicks")
    picked = dialog.locator('.tr-ask-opt[aria-pressed="true"]')
    expect(toggle).to_have_text("Clear all")
    toggle.click()
    expect(picked).to_have_count(0)
    expect(dialog.locator("#chiefAnswersDone")).to_be_disabled()
    expect(toggle).to_have_text("Pick all recommended")
    toggle.click()
    expect(picked).to_have_count(3)


def _assert_one_pick_after_a_clear_is_sent_alone(page: Page, dialog, posts: list) -> None:
    """Clear all, pick one option, Done: that answer alone is sent and the others stay open."""
    dialog.locator("#chiefAnswersPicks").click()
    dialog.locator(".chief-answer").nth(0).locator(".tr-ask-opt").nth(1).click()
    expect(dialog.locator("#chiefAnswersPicks")).to_have_text("Clear all")
    dialog.locator("#chiefAnswersDone").click()
    expect(page.locator("#toast")).to_contain_text("Received")
    assert posts[-1]["data"] == (
        "Answers from the Board (1 of 4):\n"
        "1. [fleet-config#959] Approve the four plans? → Only the first {id: q-plans}\n"
        "Skipped: 2, 3, 4"
    ), posts
    rows = page.locator("#boardChiefPlan li.board-plan-waiting")
    expect(rows.nth(0)).to_contain_text("answered, waiting for the chief")
    expect(rows.nth(3)).not_to_contain_text("answered")


def _assert_all_sent_leaves_an_enabled_close(page: Page, dialog) -> None:
    """#2905: with nothing left to ask, the main button is an enabled Close, an answer
    still "Not confirmed" included; closing keeps that answer on the Chief's plan card."""
    blocks = dialog.locator(".chief-answer")
    blocks.nth(1).locator(".tr-ask-opt").nth(0).click()
    blocks.nth(2).locator(".tr-ask-input").fill("yes")
    done = dialog.locator("#chiefAnswersDone")
    with page.expect_request(re.compile(r".*/api/board/answers$")) as request:
        done.click()
    expect(blocks).to_have_count(0)

    later = time.time() + 1
    payload = _board_payload(with_chief=True)
    payload["answer_jobs"] = [{
        "key": request.value.post_data_json["chief"]["key"], "kind": "chief_send", "label": "chief",
        "state": "unconfirmed", "reason": "typed into the chief; Enter waits for its turn to end",
        "detail": "", "attempts": 1, "created_at": later, "updated_at": later,
    }]
    page.route(re.compile(r".*/api/board(?:\?.*)?$"), lambda route: route.fulfill(json=payload))
    # The open sheet is modal, so the poll is run as the Board's own button runs it.
    page.locator("#boardRefresh").dispatch_event("click")
    expect(dialog.locator(".answer-job")).to_contain_text("Not confirmed")
    expect(done).to_be_enabled()
    expect(done).to_have_text("Close")
    done.click()
    expect(dialog).to_be_hidden()
    expect(page.locator("#boardChiefPlan .board-plan-group-sent .answer-job")).to_contain_text("Not confirmed")


def test_done_alone_sends_the_recommendations_and_a_long_answer_is_kept_whole(
    authed_page: Page, base_url: str, tmp_path
) -> None:
    """#2382: a sheet the owner agrees with is one tap. Each recommended option starts picked
    (every recommended one on a multi-select, none where the recommendation marks no option), so
    Done straight after opening sends them all in one message; the rest go as skipped.

    The sheet's one toggle clears every pick and picks the recommended ones again, so one answer
    out of many is a clear, a tap and Done.

    A dictated answer is not cut at 500: 5,000 characters stay in the field and ride the one
    message whole, with no limit line far from the cap. Near the cap the field says how many
    characters are left, before Send.

    With every question answered and sent, the main button closes the sheet (#2905)."""
    posts = _capture_chief_input(authed_page)
    _mock_ensure(authed_page, {})
    open_sheet_with_answer(authed_page, base_url, tmp_path, None)
    dialog = authed_page.locator("#chiefAnswersDialog")
    expect(dialog.locator(".chief-answer")).to_have_count(4)
    _assert_picks_toggle_round_trip(dialog)
    dialog.locator("#chiefAnswersDone").click()
    expect(authed_page.locator("#toast")).to_contain_text("Received")
    assert posts == [{
        "data": (
            "Answers from the Board (2 of 4):\n"
            "1. [fleet-config#959] Approve the four plans? → Yes, all four (recommended) {id: q-plans}\n"
            "4. Which apps? → A (recommended), C (recommended) {id: q-multi}\n"
            "Skipped: 2, 3"
        ),
        "submit": True,
    }], posts

    authed_page.reload()
    open_sheet_with_answer(authed_page, base_url, tmp_path, 5000)
    field = dialog.locator(".chief-answer").nth(0).locator(".tr-ask-input")
    assert len(field.input_value()) == 5000
    count = dialog.locator(".chief-answer").nth(0).locator(".tr-ask-count")
    expect(count).to_be_hidden()

    dialog.locator("#chiefAnswersDone").click()
    expect(authed_page.locator("#toast")).to_contain_text("Received")
    sent = posts[1]["data"]
    assert ("word " * 1001)[:4999].strip() + "x" in sent, "the 5,000-character answer must arrive whole"

    authed_page.reload()
    open_sheet_with_answer(authed_page, base_url, tmp_path, 19500)
    expect(count).to_have_text("500 characters left")

    authed_page.reload()
    open_sheet_with_answer(authed_page, base_url, tmp_path, None)
    _assert_one_pick_after_a_clear_is_sent_alone(authed_page, dialog, posts)

    authed_page.reload()
    open_sheet_with_answer(authed_page, base_url, tmp_path, None)
    _assert_all_sent_leaves_an_enabled_close(authed_page, dialog)

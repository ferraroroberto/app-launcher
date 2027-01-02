"""The answer tools' two halves against a fake launcher: the read-back half
sends nothing, the send half sends once and only to the prompt read out,
and every refusal is spoken."""

from __future__ import annotations

import pytest

from src.voice_connector.answers import VoiceToolError, choose, cut_middle
from src.voice_connector.launcher import LauncherError
from src.voice_connector.tooling import chief_answers, prompt_answers, sessions
from tests._voice_launcher import (
    CHIEF_SID,
    LANE_SID,
    FakeLauncher,
    Transcript,
    card,
    row,
)

QUESTION = {"question": "Which database?", "header": "DB", "multiSelect": False,
            "options": [{"label": "Postgres", "description": ""}, {"label": "SQLite", "description": ""}]}
PICKER = {"available": True, "showing": True, "answerable": True, "reason": None, "plan": "Add the cache layer.",
          "options": [{"n": 1, "label": "Yes, and auto-accept edits", "kind": "approve"},
                      {"n": 2, "label": "Yes, manually approve edits", "kind": "approve"},
                      {"n": 3, "label": "Tell Claude what to change", "kind": "feedback"}]}
PROMPT = {"available": True, "showing": True, "recognised": True, "answerable": True, "reason": None,
          "title": "Bash command", "text": "git status", "question": "Do you want to proceed?",
          "options": [{"n": 1, "label": "Yes"}, {"n": 2, "label": "No"}],
          "allow": {"n": 1, "label": "Yes"}, "deny": {"n": 2, "label": "No"}}


@pytest.fixture
def launcher():
    f = FakeLauncher()
    f.sessions = [row(CHIEF_SID, label="chief", manual_title="Chief"), row(LANE_SID, manual_title="Lane")]
    return f


def _ask(f, call_id="toolu_1", question=QUESTION):
    t = f.transcripts.setdefault(LANE_SID, Transcript())
    t.add("assistant", "Before I go on:")
    t.add("tool_call", "", name="AskUserQuestion", questions=[question], call_id=call_id, result=None)


def _spoken(fn, *args):
    with pytest.raises(VoiceToolError) as exc:
        fn(*args)
    return str(exc.value)


# ------------------------------------------------------------------ matching

@pytest.mark.parametrize("said, index", [("2", 1), ("option 2", 1), ("sqlite", 1), ("Postgres", 0)])
def test_a_choice_names_one_option(said, index):
    assert choose(["Postgres", "SQLite"], said) == index


@pytest.mark.parametrize("said, words", [("yes", "More than one option"), ("mysql", "No option matches"),
                                         ("4", "There is no option 4")])
def test_a_choice_that_names_none_or_several_lists_the_options(said, words):
    message = _spoken(choose, ["Yes, and auto-accept edits", "Yes, manually approve edits", "No"], said)
    assert message.startswith(words) and "1 Yes, and auto-accept edits; 2 Yes" in message


def test_a_long_command_is_cut_from_the_middle_keeping_its_end():
    text, cut = cut_middle("echo harmless " * 40 + "&& git push --force origin main", 120)
    assert cut and text.endswith("git push --force origin main") and text.startswith("echo harmless") and "…" in text
    assert cut_middle("git status", 120) == ("git status", False)


# ------------------------------------------------------------------ question

def test_a_question_is_read_back_without_a_send_then_sent_once(launcher):
    _ask(launcher)
    held = prompt_answers.question_hold(launcher.get, "lane", "sqlite", None)
    assert launcher.writes == []
    assert "Lane" in held["summary"] and "Which database?" in held["summary"] and "SQLite" in held["summary"]
    sent = prompt_answers.question_send(launcher.get, launcher.post, held["arguments"])
    assert launcher.writes == [(f"/api/claude-code/sessions/{LANE_SID}/answer",
                                {"tool_use_id": "toolu_1", "answers": [{"option": 2}]})]
    assert sent["delivery"] == "unconfirmed" and sent["message"].startswith("Sent")


def test_free_text_answers_in_the_owner_words(launcher):
    _ask(launcher)
    held = prompt_answers.question_hold(launcher.get, "lane", None, "use DuckDB")
    assert held["arguments"]["answers"] == [{"text": "use DuckDB"}]


def test_a_question_that_changed_or_was_answered_before_the_confirm_sends_nothing(launcher):
    _ask(launcher)
    held = prompt_answers.question_hold(launcher.get, "lane", "1", None)
    _ask(launcher, call_id="toolu_2")
    assert "changed" in _spoken(prompt_answers.question_send, launcher.get, launcher.post, held["arguments"])
    launcher.transcripts[LANE_SID].entries[-1]["result"] = "Postgres"
    held2 = dict(held["arguments"], tool_use_id="toolu_2")
    assert "already answered" in _spoken(prompt_answers.question_send, launcher.get, launcher.post, held2)
    assert launcher.writes == []


def test_the_routes_409_is_the_prompt_changed(launcher):
    _ask(launcher)
    held = prompt_answers.question_hold(launcher.get, "lane", "1", None)
    launcher.answers["answer"] = LauncherError(409, "This question is no longer waiting for an answer")
    assert "changed" in _spoken(prompt_answers.question_send, launcher.get, launcher.post, held["arguments"])


def test_nothing_waiting_and_a_secret_are_refused(launcher):
    assert "not waiting on a question" in _spoken(prompt_answers.question_hold, launcher.get, "lane", "1", None)
    _ask(launcher)
    assert "credentials" in _spoken(prompt_answers.question_hold, launcher.get, "lane", None,
                                    "the password is hunter22")


# ------------------------------------------------------- a round of questions

def _q(n, recommended=2):
    """A question of a round: three options, the recommended one marked as the asker does."""
    labels = [f"Alpha {n}", f"Beta {n}", f"Gamma {n}"]
    labels[recommended - 1] += " (Recommended)"
    return {"question": f"Question {n}?", "header": f"Q{n}", "multiSelect": False,
            "options": [{"label": label, "description": ""} for label in labels]}


def _round(f, sizes=(4, 3)):
    """A turn that asks 7 questions as two parallel calls; the second shows once the first has its result."""
    t = f.transcripts.setdefault(LANE_SID, Transcript())
    t.add("assistant", "Seven decisions:")
    n = 0
    for index, size in enumerate(sizes, start=1):
        t.add("tool_call", "", name="AskUserQuestion", call_id=f"toolu_{index}", result=None,
              questions=[_q(n + k + 1) for k in range(size)])
        n += size

    def answered(path, body):
        for e in t.entries:
            if e.get("call_id") == body["tool_use_id"]:
                e["result"] = "answered"
    f.on_write = answered


def test_a_round_of_seven_in_two_calls_is_held_as_one_counted_batch_then_sent_in_order(launcher):
    _round(launcher)
    launcher.cards = [card(LANE_SID, "awaiting-decision", decision="question")]
    prompts = sessions.list_pending_prompts(launcher.get, "lane")
    row_ = next(p for p in prompts["prompts"] if p["session"] == LANE_SID[:8])
    assert [q["number"] for q in row_["questions"]] == [1, 2, 3, 4, 5, 6, 7]
    assert [q["group"] for q in row_["questions"]] == [1, 1, 1, 1, 2, 2, 2]
    assert row_["text"].startswith("7 questions, in 2 groups are waiting")
    assert row_["questions"][0]["recommended"] == "Beta 1 (Recommended)"

    held = prompt_answers.questions_hold(launcher.get, "lane", [
        {"question": 1, "choice": "Alpha 1"}, {"question": 2, "choice": "recommended"},
        {"question": 3, "text": "something else"}], True)
    assert launcher.writes == []
    assert "7 questions, in 2 groups" in held["summary"] and "something else" in held["summary"]
    sent = prompt_answers.questions_send(launcher.get, launcher.post, held["arguments"])
    assert [(w[1]["tool_use_id"], len(w[1]["answers"])) for w in launcher.writes] == [("toolu_1", 4), ("toolu_2", 3)]
    first = launcher.writes[0][1]["answers"]
    assert first == [{"option": 1}, {"option": 2}, {"text": "something else"}, {"option": 2}]
    assert launcher.writes[1][1]["answers"] == [{"option": 2}] * 3
    assert sent["delivery"] == "unconfirmed" and "7 answers" in sent["message"]


def test_an_answer_left_out_is_asked_for_unless_the_rest_is_recommended(launcher):
    _round(launcher)
    message = _spoken(prompt_answers.questions_hold, launcher.get, "lane", [{"question": 1, "choice": "1"}], False)
    assert "7 questions and 6 have no answer yet: 2, 3, 4, 5, 6, 7" in message and launcher.writes == []
    none_marked = _q(1)
    none_marked["options"][1]["label"] = "Beta 1"
    launcher.transcripts[LANE_SID].entries[-2]["questions"][0] = none_marked
    assert "Question 1 marks no single recommended" in _spoken(
        prompt_answers.questions_hold, launcher.get, "lane", [], True)


def test_a_wrong_number_or_a_double_answer_sends_nothing(launcher):
    _round(launcher)
    assert "no question 8" in _spoken(prompt_answers.questions_hold, launcher.get, "lane", [{"question": 8, "choice": "1"}], True)
    assert "answered twice" in _spoken(prompt_answers.questions_hold, launcher.get, "lane",
                                       [{"question": 1, "choice": "1"}, {"question": 1, "choice": "2"}], True)
    assert "Question 1: " in _spoken(prompt_answers.questions_hold, launcher.get, "lane",
                                     [{"question": 1, "choice": "Delta"}], True)


def test_a_single_answer_tool_points_at_the_round(launcher):
    _round(launcher)
    assert "7 questions, in 2 groups, at once: answer them with answer_questions" in _spoken(
        prompt_answers.question_hold, launcher.get, "lane", "1", None)


def test_a_round_that_changed_before_the_confirm_sends_nothing(launcher):
    _round(launcher)
    held = prompt_answers.questions_hold(launcher.get, "lane", [], True)
    launcher.transcripts[LANE_SID].entries[-1]["result"] = "answered"
    assert "changed" in _spoken(prompt_answers.questions_send, launcher.get, launcher.post, held["arguments"])
    launcher.transcripts[LANE_SID].entries[-2]["result"] = "answered"
    assert "already answered" in _spoken(prompt_answers.questions_send, launcher.get, launcher.post, held["arguments"])
    assert launcher.writes == []


def test_a_call_behind_another_is_said_not_to_be_answerable_yet(launcher):
    _round(launcher)
    held = prompt_answers.questions_hold(launcher.get, "lane", [], True)
    launcher.on_write = None
    launcher.answers["answer"] = LauncherError(409, "The terminal is showing another question first: answer that one, then this")
    assert "showing another question first" in _spoken(prompt_answers.questions_send, launcher.get,
                                                       launcher.post, held["arguments"])


def test_a_second_call_that_never_comes_up_says_how_far_it_got(launcher, monkeypatch):
    monkeypatch.setattr(prompt_answers, "SETTLE_POLLS", 2)
    monkeypatch.setattr(prompt_answers, "SETTLE_S", 0)
    _round(launcher)
    held = prompt_answers.questions_hold(launcher.get, "lane", [], True)
    launcher.on_write = None
    message = _spoken(prompt_answers.questions_send, launcher.get, launcher.post, held["arguments"])
    assert message.startswith("Sent 1 of 2 groups") and len(launcher.writes) == 1


# ---------------------------------------------------------------------- plan

def test_a_plan_answer_is_held_then_sent_with_its_label(launcher):
    launcher.pickers[LANE_SID] = dict(PICKER)
    held = prompt_answers.plan_hold(launcher.get, "lane", "2", None)
    assert launcher.writes == [] and "Add the cache layer" in held["summary"]
    prompt_answers.plan_send(launcher.get, launcher.post, held["arguments"])
    assert launcher.writes[0][1] == {"option": 2, "label": "Yes, manually approve edits"}


def test_feedback_alone_picks_the_feedback_option(launcher):
    launcher.pickers[LANE_SID] = dict(PICKER)
    held = prompt_answers.plan_hold(launcher.get, "lane", None, "split it in two")
    prompt_answers.plan_send(launcher.get, launcher.post, held["arguments"])
    assert launcher.writes[0][1] == {"option": 3, "label": "Tell Claude what to change", "feedback": "split it in two"}


def test_a_plan_answered_elsewhere_or_detached_sends_nothing(launcher):
    launcher.pickers[LANE_SID] = dict(PICKER)
    held = prompt_answers.plan_hold(launcher.get, "lane", "1", None)
    launcher.pickers[LANE_SID] = {"available": True, "showing": False, "reason": "not_showing"}
    assert "already answered" in _spoken(prompt_answers.plan_send, launcher.get, launcher.post, held["arguments"])
    launcher.pickers[LANE_SID] = {"available": False, "showing": False, "reason": "detached"}
    assert "detached" in _spoken(prompt_answers.plan_hold, launcher.get, "lane", "1", None)
    assert launcher.writes == []


# ---------------------------------------------------------------- permission

def test_a_permission_summary_names_the_tool_and_the_cut_command(launcher):
    launcher.permissions[LANE_SID] = dict(PROMPT, text="echo ok " * 60 + "&& rm -rf build")
    held = prompt_answers.permission_hold(launcher.get, "lane", "allow")
    assert "Bash command" in held["summary"] and "rm -rf build" in held["summary"]
    assert held["summary"].endswith("The rest is on screen.") and launcher.writes == []
    prompt_answers.permission_send(launcher.get, launcher.post, held["arguments"])
    path, body = launcher.writes[0]
    assert path.endswith("/permission-answer") and body["answer"] == "allow" and body["option"] == 1


def test_a_permission_for_a_session_not_the_owners_is_refused_as_the_launcher_says(launcher):
    launcher.permissions[CHIEF_SID] = {"available": False, "showing": False, "reason": "not_owner",
                                       "detail": "this is the Chief session"}
    message = _spoken(prompt_answers.permission_hold, launcher.get, "chief", "allow")
    assert "this is the Chief session" in message and "only your own sessions" in message
    assert launcher.writes == []


def test_a_permission_prompt_that_changed_sends_nothing(launcher):
    launcher.permissions[LANE_SID] = dict(PROMPT)
    held = prompt_answers.permission_hold(launcher.get, "lane", "deny")
    launcher.permissions[LANE_SID] = dict(PROMPT, text="git push")
    assert "changed" in _spoken(prompt_answers.permission_send, launcher.get, launcher.post, held["arguments"])
    assert launcher.writes == []


# --------------------------------------------------------------------- chief

PLAN = {"state": "ok", "updated_at": "2026-12-18T09:00:00Z", "answered": [],
        "waiting_on_roberto": [  # term-name-exempt: the plan format's own field name
            {"id": "q-cache", "ref": "app-launcher#12", "question": "Ship the cache now?",
             "options": [{"label": "Yes, ship it", "recommended": True}, {"label": "Wait a week"}]}]}
OWNER = {"ref": "app-launcher#40", "repo": "app-launcher", "kind": "validate-after", "title": "Dark mode",
         "group": "validate_to_close", "mark": None}


@pytest.fixture
def board(launcher):
    launcher.chief_plan = dict(PLAN)
    launcher.owner_items = [dict(OWNER)]
    launcher.cards = [card(CHIEF_SID, label="chief")]
    return launcher


def _sheet_body(body):
    """The posted body with its fresh keys blanked, to compare with a recorded sheet request."""
    out = {"owner": [dict(o, key="K") for o in body["owner"]], "chief": body["chief"] and dict(body["chief"], key="K")}
    if out["chief"]:
        out["chief"]["owner_lines"] = [dict(x, key="K") for x in out["chief"]["owner_lines"]]
    return out


def test_a_chief_question_posts_what_the_sheet_posts(board):
    held = chief_answers.chief_hold(board.get, "1", "ship", None)
    assert board.writes == [] and "Ship the cache now?" in held["summary"]
    chief_answers.chief_send(board.get, board.post, held["arguments"])
    (path, body), = board.writes
    # Recorded from the sheet (board-answers.js answersBody) for option 1 of this one question.
    assert path == "/api/board/answers" and _sheet_body(body) == {"owner": [], "chief": {
        "key": "K", "owner_heading": "Owner checks answered on the Board:", "owner_lines": [], "also": "",
        "head": "Answers from the Board (1 of 1):\n1. [app-launcher#12] Ship the cache now? \u2192 "
                "Yes, ship it (recommended) {id: q-cache}",
        "plan_updated_at": "2026-12-18T09:00:00Z", "answered_ids": ["q-cache"]}}


def test_an_owner_check_posts_what_the_sheet_posts(board):
    held = chief_answers.chief_hold(board.get, "app-launcher#40", "problem found", "the toggle is gone")
    chief_answers.chief_send(board.get, board.post, held["arguments"])
    (_path, body), = board.writes
    # Recorded from the sheet (owner mode, Validate to close) for Problem found with that text.
    assert _sheet_body(body) == {
        "owner": [{"key": "K", "ref": "app-launcher#40", "kind": "validate-after", "answer": "problem",
                   "text": "the toggle is gone"}],
        "chief": {"key": "K", "head": "", "owner_heading": "Owner checks answered on the Board: Validate to close",
                  "owner_lines": [{"key": "K", "line": "[app-launcher#40] Problem found validating Dark mode: "
                                                       "the toggle is gone (please file a fix)"}],
                  "also": "", "plan_updated_at": "2026-12-18T09:00:00Z", "answered_ids": []}}


def test_a_chief_question_answered_or_changed_before_the_confirm_sends_nothing(board):
    held = chief_answers.chief_hold(board.get, "1", "2", None)
    board.chief_plan = dict(PLAN, answered=["q-cache"])
    assert "already answered" in _spoken(chief_answers.chief_send, board.get, board.post, held["arguments"])
    board.chief_plan = dict(PLAN, updated_at="2026-12-18T10:00:00Z")
    assert "changed" in _spoken(chief_answers.chief_send, board.get, board.post, held["arguments"])
    assert board.writes == []


def test_a_question_the_launcher_says_is_already_answered_is_not_reported_sent(board):
    held = chief_answers.chief_hold(board.get, "1", "ship", None)
    reply = {"jobs": [], "already": [{"key": "q-cache", "reason": "answered", "answer": ""}]}
    spoken = _spoken(chief_answers.chief_send, board.get, lambda path, body: (200, reply), held["arguments"])
    assert "already answered" in spoken


def test_the_chief_not_running_stops_a_question(board):
    board.cards = []
    assert "not running" in _spoken(chief_answers.chief_hold, board.get, "1", "1", None)

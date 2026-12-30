"""The items that wait on the owner, as the voice reads return them: every
field in full, "not written" and "not read" kept apart, and a cut said aloud.
The parity with the drawn answer sheet is tests/e2e/board/_voice_parity.py."""

from __future__ import annotations

import json

import pytest

from src.chief.planning import plan as chief_plan
from src.voice_connector.tooling import sessions, waiting_items
from tests._voice_launcher import LANE_SID, FakeLauncher, Transcript, card, row

WAITING = "waiting_on_roberto"  # term-name-exempt: the plan format's own field name

LAYOUT = {
    "id": "q-layout", "ref": "demo#1349", "repo": "demo", "question": "Approve the layout epic?",
    "detail": "Seven folders are proposed. Three points to settle first.",
    "recommendation": "Approve: each folder moves on its own.", "asked_at": "2026-12-20",
    "options": [{"label": "Approve", "description": "Start with the first folder", "recommended": True},
                {"label": "Hold", "description": "Nothing moves"}, {"label": "Drop it"}],
}
CHECK = {
    "ref": "demo#9", "title": "Read-aloud", "url": "https://github.com/octo/demo/issues/9", "state": "OPEN",
    "kind": "validate-after", "block": True, "note": "complete", "reason": "a live phone", "try": "tap play",
    "run": [{"where": "elevated", "text": "<root>/demo/tray.bat --restart"}], "expect": "a hint appears",
    "proof": [], "since": "2026-10-31", "mark": None,
}


@pytest.fixture
def launcher():
    f = FakeLauncher()
    f.sessions = [row(LANE_SID, manual_title="Lane")]
    f.cards = [card(LANE_SID)]
    return f


@pytest.fixture
def ask(launcher, tmp_path):
    """The connector's chief questions for a plan file holding ``items``."""
    def _ask(*items):
        path = tmp_path / "plan.json"
        path.write_text(json.dumps({"version": 1, WAITING: list(items)}), encoding="utf-8")
        launcher.chief_plan = chief_plan.read_chief_plan(path, "octo")
        return sessions.list_pending_prompts(launcher.get)["chief_questions"]
    return _ask


def test_a_chief_question_carries_everything_needed_to_decide(launcher, ask):
    (question,) = ask(LAYOUT)
    assert question == {
        "number": 1, "summary": "demo#1349: Approve the layout epic?", "id": "q-layout", "ref": "demo#1349",
        "url": "https://github.com/octo/demo/issues/1349", "repo": "demo", "asked_at": "2026-12-20",
        "question": LAYOUT["question"], "detail": LAYOUT["detail"], "recommend": LAYOUT["recommendation"],
        "options": [
            {"label": "Approve", "description": "Start with the first folder", "recommended": True},
            {"label": "Hold", "description": "Nothing moves", "recommended": False},
            {"label": "Drop it", "description": None, "recommended": False},
        ],
        "recommended": ["Approve"], "several_may_apply": False,
    }
    assert sessions.read_chief_plan(launcher.get)["questions"] == [question]


def test_a_field_of_the_wrong_type_is_unknown_and_one_left_out_is_null(ask):
    (question,) = ask({"question": "Which?", "detail": {"a": 1}, "options": "Yes", "multi": "no",
                       "asked_at": "soon", "ref": None})
    assert [question[k] for k in ("detail", "options", "recommended", "several_may_apply", "asked_at")] == ["unknown"] * 5
    assert question["recommend"] is None and question["ref"] is None and question["id"] is None
    (question,) = ask({"question": "Which?", "options": [{"label": "A", "description": ["x"]}]})
    assert question["options"][0]["description"] == "unknown"


def test_a_very_long_detail_says_it_was_cut(ask):
    (question,) = ask({**LAYOUT, "detail": "word " * 2000})
    assert len(question["detail"]) < waiting_items.TEXT_CAP + 100
    assert question["detail"].endswith("of 9999 characters; the rest is on screen)")


def test_an_owner_check_carries_its_reason_try_run_and_expect(launcher):
    launcher.owner_items = [CHECK]
    (check,) = sessions.list_pending_prompts(launcher.get)["owner_checks"]
    assert (check["reason"], check["try"], check["expect"]) == ("a live phone", "tap play", "a hint appears")
    assert check["run"] == [{"where": "Elevated shell", "text": "<root>/demo/tray.bat --restart"}]
    assert check["group"] == "Validate to close" and "note" not in check


@pytest.mark.parametrize("change, expected", [
    ({"note": "unknown", "block": False, "reason": "", "try": "", "run": [], "expect": ""}, "unknown"),
    ({"note": "no-run", "reason": "", "try": "", "run": [], "expect": ""}, None),
])
def test_an_unconfirmed_note_is_unknown_and_an_unwritten_field_is_null(change, expected):
    check = waiting_items.owner_check({**CHECK, **change})
    assert [check[k] for k in ("reason", "try", "run", "expect")] == [expected] * 4


def test_a_try_not_yet_quoted_from_the_issue_is_unknown():
    assert waiting_items.owner_check({**CHECK, "try": "", "try_unread": True})["try"] == "unknown"
    quoted = {**CHECK, "try": "", "try_from": "Test plan", "try_lines": ["Tap it", "Look"]}
    assert waiting_items.owner_check(quoted)["try"] == "From the issue's test plan: Tap it; Look"


def test_lists_that_could_not_be_read_are_not_nothing_waiting(launcher, monkeypatch, clock):
    launcher.chief_plan = {"state": "unreadable"}
    section = {"available": False, "items": []}
    real = launcher.get
    monkeypatch.setattr(launcher, "get", lambda path, params=None: (
        {**real(path, params), "owner_checks": section} if path == sessions.BOARD else real(path, params)))
    answer = sessions.list_pending_prompts(launcher.get)
    assert answer["chief_questions"] == "unknown" and answer["owner_checks"] == "loading"
    assert "plan cannot be read" in answer["message"] and "Ask again" in answer["message"]

    launcher.chief_plan = {"state": "empty"}
    section = {"available": True, "items": [], "error": "x", "unknown": [{"repo": "other", "reason": "403"}]}
    message = sessions.list_pending_prompts(launcher.get)["message"]
    assert "out of date" in message and "of other could not be read" in message and "Nothing" not in message


def test_a_sessions_question_carries_its_options(launcher):
    launcher.cards = [card(LANE_SID, "awaiting-decision", decision="question")]
    t = launcher.transcripts[LANE_SID] = Transcript()
    t.add("tool_call", "", name="AskUserQuestion", call_id="toolu_1", result=None, questions=[
        {"question": "Which database?", "header": "DB", "multiSelect": True,
         "options": [{"label": "Postgres", "description": "Runs apart"}, {"label": "SQLite", "description": ""}]}])
    (prompt,) = sessions.list_pending_prompts(launcher.get)["prompts"]
    assert prompt["questions"] == [{
        "number": 1, "group": 1, "question": "Which database?", "several_may_apply": True,
        "options": [{"label": "Postgres", "description": "Runs apart"}, {"label": "SQLite", "description": None}]}]

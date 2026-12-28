"""Chat's AskUserQuestion card (#1149): reading the call, gating an answer,
and turning a pick into the picker's keystrokes.

The keystroke sequences pinned here are the ones probed against a live
Claude Code 2.1.281 picker, in both a PTY and a detached console (evidence on
the issue): a digit jump-selects (and, for a single-select question, moves
on), Tab leaves a multi-select question, option ``n + 1`` opens the typed
answer, and a multi-part call ends on a review tab whose ``1`` submits. A
multi-select's typed answer (2.1.316) needs the cursor on its row: Ctrl+N
per option, the text, then Tab + Enter.
Every transcript here is synthetic.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List

import pytest

from src.ask_user_question import (
    answer_keystrokes,
    answers_from_result,
    questions_from_input,
)
from src.board.live.pending_decision import pending_decision_calls
from src.session_view.reading import transcript as st
from src.session_view.screen import agy_question
from tests._pc_trust import treat_testclient_as_pc


def _q(question: str, labels: List[str], multi: bool = False) -> Dict[str, Any]:
    return {
        "question": question, "header": question.split()[0], "multiSelect": multi,
        "options": [{"label": lab, "description": f"about {lab}"} for lab in labels],
    }


COLOUR = _q("Pick a colour", ["Red", "Green", "Blue"])
SIZE = _q("Pick a size", ["Small", "Large"])
FRUIT = _q("Pick fruits", ["Apple", "Banana", "Cherry"], multi=True)


# ------------------------------------------------------------- keystrokes


@pytest.mark.parametrize("questions,answers,keys", [
    # One single-select question: the digit alone answers it. An Enter after
    # it would land in the composer once the picker has closed.
    ([COLOUR], [{"option": 2}], [("2", False)]),
    # "Type something" is option n + 1, then the text, then Enter.
    ([COLOUR], [{"text": "Purple haze"}], [("4", False), ("Purple haze", True)]),
    # Two questions: a digit each, then the review tab's "Submit answers".
    ([COLOUR, SIZE], [{"option": 3}, {"option": 2}], [("3", False), ("2", False), ("1", False)]),
    # A lone multi-select has no review tab: Tab lands on its Submit row and
    # Enter records the answer. A "1" would untick option 1 or stay in the
    # composer. Toggles go in pick order, however they were tapped.
    ([FRUIT], [{"options": [3, 1]}], [("1", False), ("3", False), ("\t", True)]),
    # The mixed call probed end to end through the route in both kinds.
    ([FRUIT, COLOUR], [{"options": [2, 3]}, {"text": "Teal blue"}],
     [("2", False), ("3", False), ("\t", False), ("4", False), ("Teal blue", True), ("1", False)]),
    # Multi-select typed text (2.1.316): Ctrl+N once per option walks the
    # cursor to "Type something", the text fills it, Tab + Enter moves on.
    ([FRUIT], [{"text": "Teal blue"}],
     [("\x0e", False)] * 3 + [("Teal blue", False), ("\t", True)]),
    ([FRUIT], [{"options": [3, 1], "text": "Teal blue"}],
     [("1", False), ("3", False)] + [("\x0e", False)] * 3
     + [("Teal blue", False), ("\t", True)]),
    # Enter on the multi-select's "Next" row leads into the next question.
    ([FRUIT, SIZE], [{"options": [2], "text": "Teal blue"}, {"option": 2}],
     [("2", False)] + [("\x0e", False)] * 3
     + [("Teal blue", False), ("\t", True), ("2", False), ("1", False)]),
])
def test_keystrokes_match_the_probed_picker(questions, answers, keys):
    assert answer_keystrokes(questions, answers) == keys


def test_typed_answer_keeps_line_breaks_and_drops_other_control_keys():
    """``\\n`` is a new line in the picker; a tab or Esc would be a key."""
    raw = "  two\r\nlines\twith\x1b tabs  "
    assert answer_keystrokes([COLOUR], [{"text": raw}]) == [("4", False), ("two\nlines with tabs", True)]


@pytest.mark.parametrize("questions,answers,why", [
    ([COLOUR], [], "expected 1 answer"),
    ([COLOUR], [{"option": 4}], "out of range"),        # 4 is "Type something", not an option
    ([COLOUR], [{"option": 0}], "out of range"),
    ([COLOUR], [{"option": True}], "out of range"),     # a bool is not an index
    ([COLOUR], [{"option": "2"}], "out of range"),
    ([COLOUR], [{"text": "   "}], "empty"),
    ([COLOUR], [{"text": "x" * 20_001}], "over 20000"),
    ([FRUIT], [{"options": []}], "at least one"),
    ([FRUIT], [{"options": [1, 1]}], "out of range"),
    ([FRUIT], [{}], "at least one option or type"),
    ([FRUIT], [{"options": [1], "text": "   "}], "empty"),
    ([FRUIT], [{"text": "x" * 20_001}], "over 20000"),
    ([COLOUR], ["2"], "not an object"),
    ([], [], "no options"),
    ([_q("Too many", [str(i) for i in range(9)])], [{"option": 1}], "too many options"),
])
def test_a_malformed_answer_builds_no_keys(questions, answers, why):
    with pytest.raises(ValueError, match=why):
        answer_keystrokes(questions, answers)


# ---------------------------------------------------------------- reading


def test_questions_are_sanitized_and_an_unknown_shape_is_refused():
    raw = {"questions": [dict(COLOUR, question="  Pick a colour  ", extra="dropped")]}
    out = questions_from_input(raw)
    assert out == [{
        "question": "Pick a colour", "header": "Pick", "multiSelect": False,
        "options": [{"label": lab, "description": f"about {lab}"} for lab in ("Red", "Green", "Blue")],
    }]
    # Anything this reader doesn't know keeps the generic row instead.
    for bad in ({}, {"questions": "x"}, {"questions": [{"options": []}]},
                {"questions": [{"options": [{"description": "no label"}]}]}):
        assert questions_from_input(bad) is None, bad


def test_answers_come_from_the_line_and_a_declined_call_has_none():
    assert answers_from_result({"answers": {"Pick a colour": "Green"}, "questions": []}) == {"Pick a colour": "Green"}
    assert answers_from_result("User rejected tool use") is None
    assert answers_from_result({"answers": {}}) is None


def _jsonl(path: Path, rows: List[Dict[str, Any]]) -> Path:
    path.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
    return path


def _ask(tid: str, questions: List[Dict[str, Any]], mid: str = "m1", **extra: Any) -> Dict[str, Any]:
    row = {"type": "assistant", "timestamp": "2026-09-24T02:00:00Z",
           "message": {"id": mid, "role": "assistant", "content": [
               {"type": "tool_use", "id": tid, "name": "AskUserQuestion",
                "input": {"questions": questions}}]}}
    row.update(extra)
    return row


def _answer(tid: str, answers: Any, error: bool = False) -> Dict[str, Any]:
    block = {"type": "tool_result", "tool_use_id": tid, "content": "answered"}
    if error:
        block["is_error"] = True
    return {"type": "user", "timestamp": "2026-09-24T02:00:05Z", "toolUseResult": answers,
            "message": {"role": "user", "content": [block]}}


def _pending(path: Any) -> Any:
    """The call the terminal is showing, or ``None``."""
    return next(iter(pending_decision_calls(path)), None)


def _lines(path: Path):
    raw, pos, out = path.read_bytes(), 0, []
    for chunk in raw.split(b"\n"):
        if chunk.strip():
            out.append((pos, chunk.decode("utf-8")))
        pos += len(chunk) + 1
    return out


def test_claude_entries_carry_the_question_and_its_answer(tmp_path: Path):
    path = _jsonl(tmp_path / "t.jsonl", [
        _ask("t1", [COLOUR]),
        _answer("t1", {"questions": [COLOUR], "answers": {"Pick a colour": "Green"}}),
        {"type": "assistant", "timestamp": "2026-09-24T02:00:06Z", "message": {
            "id": "m2", "role": "assistant", "content": [
                {"type": "tool_use", "id": "t2", "name": "Read", "input": {"file_path": "a.md"}}]}},
        _answer("t2", "file body"),
    ])
    ask, read = st.claude_entries(_lines(path))
    assert ask["name"] == "AskUserQuestion" and ask["call_id"] == "t1"
    assert [o["label"] for o in ask["questions"][0]["options"]] == ["Red", "Green", "Blue"]
    assert ask["answers"] == {"Pick a colour": "Green"}
    # The generic path is untouched for every other tool.
    assert "questions" not in read and "call_id" not in read and "answers" not in read
    assert read["summary"] == "a.md"


def test_an_answer_whose_call_is_on_an_earlier_page_still_carries_it(tmp_path: Path):
    """The live tick can settle the call before its result arrives; the
    standalone result keeps the picks so the card can still close."""
    path = _jsonl(tmp_path / "t.jsonl", [_answer("t1", {"answers": {"Pick a colour": "Blue"}})])
    (entry,) = st.claude_entries(_lines(path))
    assert entry["kind"] == "tool_result" and entry["tool_use_id"] == "t1"
    assert entry["answers"] == {"Pick a colour": "Blue"}


def test_a_declined_question_is_marked_failed_with_no_answers(tmp_path: Path):
    path = _jsonl(tmp_path / "t.jsonl", [
        _ask("t1", [COLOUR]), _answer("t1", "User rejected tool use", error=True),
    ])
    (ask,) = st.claude_entries(_lines(path))
    assert ask["error"] is True and "answers" not in ask


# ------------------------------------------------------ pending (send gate)


def test_pending_call_is_the_newest_unanswered_question(tmp_path: Path):
    path = _jsonl(tmp_path / "t.jsonl", [
        _ask("old", [COLOUR], mid="m1"),
        _answer("old", {"answers": {"Pick a colour": "Red"}}),
        _ask("live", [SIZE], mid="m2"),
        # Newer, but a sub-agent's: never the question the user is asked.
        _ask("sub", [COLOUR], mid="m3", isSidechain=True),
    ])
    pending = _pending(path)
    assert pending["id"] == "live" and pending["name"] == "AskUserQuestion"
    assert pending["input"]["questions"][0]["question"] == "Pick a size"


def test_two_calls_in_one_turn_wait_oldest_first(tmp_path: Path):
    """Seven decisions arrive as two parallel calls (four questions each at
    most); the terminal shows the first, then the second once it is answered
    (probed on Claude Code 2.1.358)."""
    abandoned = _ask("abandoned", [FRUIT], mid="m0")
    asks = [_ask("first", [COLOUR], mid="m1"), _ask("second", [SIZE], mid="m1")]
    # A question an earlier, interrupted turn left open is not on screen.
    path = _jsonl(tmp_path / "t.jsonl", [abandoned, *asks])
    assert [call["id"] for call in pending_decision_calls(path)] == ["first", "second"]
    _jsonl(path, [abandoned, *asks, _answer("first", {"answers": {"Pick a colour": "Red"}})])
    assert _pending(path)["id"] == "second"


def test_nothing_pending_once_answered_or_unreadable(tmp_path: Path):
    path = _jsonl(tmp_path / "t.jsonl", [_ask("t1", [COLOUR]), _answer("t1", {"answers": {}})])
    assert _pending(path) is None
    assert _pending(tmp_path / "missing.jsonl") is None
    assert _pending(None) is None


# ------------------------------------------------------------------ route


def _live(kind: str = "pty", agent: str = "claude") -> Dict[str, Any]:
    return {"session_id": "s1", "kind": kind, "agent": agent, "alive": True,
            "project_dir": "E:/automation/proj", "started_at": 1_789_000_000}


@pytest.fixture
def answer_client(webapp_client, monkeypatch, tmp_path):
    """The webapp with the gate bypassed, one live Claude session whose
    transcript is ``path``, no key gap, and the PTY socket replaced by a
    recorder — nothing here opens a real socket."""
    from app.webapp.routers.sessions import session_screen as router

    treat_testclient_as_pc(monkeypatch)
    client, _, overrides = webapp_client
    session = overrides["session"]
    session.list_sessions.return_value = [_live()]
    path = tmp_path / "t.jsonl"
    from src import board
    monkeypatch.setattr(board, "state_row_for_session",
                        lambda live, rows, sid: {"transcript_path": str(path)})
    monkeypatch.setattr(router, "_ANSWER_KEY_GAP_S", 0)
    typed: List[Any] = []

    async def fake_pty(port, sid, keys):
        typed.append((sid, keys))

    monkeypatch.setattr(router, "_type_into_pty", fake_pty)
    return client, session, path, typed


def _post(client, body: Dict[str, Any]):
    return client.post("/api/claude-code/sessions/s1/answer", json=body)


def test_answer_route_is_passkey_gated():
    from src.middleware import _terminal_guard_level
    assert _terminal_guard_level("/api/claude-code/sessions/abc/answer") == "passkey"


def test_answer_types_the_keys_built_from_the_transcripts_copy(answer_client):
    client, _, path, typed = answer_client
    _jsonl(path, [_ask("t1", [COLOUR, SIZE])])
    r = _post(client, {"tool_use_id": "t1", "answers": [{"option": 1}, {"option": 2}]})
    assert r.status_code == 200, r.text
    assert r.json() == {"ok": True, "delivered": "unconfirmed", "steps": 3, "kind": "pty"}
    assert typed == [("s1", [("1", False), ("2", False), ("1", False)])]


def test_a_question_no_longer_waiting_types_nothing(answer_client):
    client, _, path, typed = answer_client
    _jsonl(path, [
        _ask("t1", [COLOUR], mid="m1"), _answer("t1", {"answers": {"Pick a colour": "Red"}}),
        _ask("t2", [SIZE], mid="m2"),
    ])
    for call_id in ("t1", "nope"):       # answered already / never existed
        r = _post(client, {"tool_use_id": call_id, "answers": [{"option": 1}]})
        assert r.status_code == 409 and "no longer waiting" in r.json()["detail"]
    assert typed == []


def test_of_two_waiting_calls_only_the_one_on_screen_takes_keys(answer_client):
    client, _, path, typed = answer_client
    asks = [_ask("first", [COLOUR, SIZE]), _ask("second", [SIZE])]
    _jsonl(path, asks)
    r = _post(client, {"tool_use_id": "second", "answers": [{"option": 1}]})
    assert r.status_code == 409 and "another question first" in r.json()["detail"]
    assert typed == []
    assert _post(client, {"tool_use_id": "first", "answers": [{"option": 1}, {"option": 2}]}).status_code == 200
    _jsonl(path, [*asks, _answer("first", {"answers": {"Pick a colour": "Red", "Pick a size": "Large"}})])
    assert _post(client, {"tool_use_id": "second", "answers": [{"option": 2}]}).status_code == 200
    assert typed == [("s1", [("1", False), ("2", False), ("1", False)]), ("s1", [("2", False)])]


def test_an_ended_session_and_a_bad_answer_are_refused(answer_client):
    client, session, path, typed = answer_client
    _jsonl(path, [_ask("t1", [COLOUR])])
    assert _post(client, {"answers": [{"option": 1}]}).status_code == 400
    r = _post(client, {"tool_use_id": "t1", "answers": [{"option": 9}]})
    assert r.status_code == 400 and "out of range" in r.json()["detail"]
    session.list_sessions.return_value = []
    r = _post(client, {"tool_use_id": "t1", "answers": [{"option": 1}]})
    assert r.status_code == 409 and "no longer running" in r.json()["detail"]
    session.list_sessions.return_value = [_live(agent="codex")]
    assert _post(client, {"tool_use_id": "t1", "answers": [{"option": 1}]}).status_code == 409
    assert typed == []


def test_an_unreachable_session_host_is_a_503_not_an_ended_session(answer_client):
    """#1308: the session may be alive; the caller should retry, not give up."""
    from src.clients.session import SessionHostError

    client, session, path, typed = answer_client
    _jsonl(path, [_ask("t1", [COLOUR])])
    session.list_sessions.side_effect = SessionHostError("timed out")
    r = _post(client, {"tool_use_id": "t1", "answers": [{"option": 1}]})
    assert r.status_code == 503 and "unreachable" in r.json()["detail"]
    assert typed == []


def test_detached_answer_is_one_console_send_per_step(answer_client):
    client, session, path, typed = answer_client
    session.list_sessions.return_value = [_live(kind="remote")]
    session.send_input.return_value = {"ok": True}
    _jsonl(path, [_ask("t1", [COLOUR])])
    r = _post(client, {"tool_use_id": "t1", "answers": [{"text": "Teal"}]})
    assert r.status_code == 200 and r.json()["kind"] == "remote"
    assert [c.args[2:] for c in session.send_input.call_args_list] == [("4", False), ("Teal", True)]
    assert typed == []


def test_a_send_that_fails_part_way_says_how_far_it_got(answer_client):
    client, session, path, _ = answer_client
    session.list_sessions.return_value = [_live(kind="remote")]
    session.send_input.side_effect = [{"ok": True}, session.SessionHostError("console gone")]
    _jsonl(path, [_ask("t1", [COLOUR, SIZE])])
    r = _post(client, {"tool_use_id": "t1", "answers": [{"option": 1}, {"option": 1}]})
    assert r.status_code == 502
    assert r.json()["detail"] == "Answer only partly sent (1 of 3 keys): check the PC console"


# ------------------------------------------------- Antigravity ask_question
#
# The log shape and keystrokes below are as an agy 1.5.29 PTY wrote and took
# them on a probe (evidence on #3074): a digit picks a single-select option
# and moves on, a multi-select's digits tick and Enter submits, n + 1 opens
# the write-in, Esc skips, and the result step reads "A<i>: <answer>".

AGY_ARGS = {"questions": [
    {"is_multi_select": False, "options": ["(Recommended) Green", "Red", "Blue"], "question": "Pick a color"},
    {"is_multi_select": True, "options": ["Apple", "Pear", "Plum"], "question": "Pick fruits"},
]}


def _agy_step(step: int, step_type: str, **extra: Any) -> Dict[str, Any]:
    row = {"step_index": step, "source": "MODEL", "type": step_type, "status": "DONE",
           "created_at": "2026-12-11T20:35:39Z"}
    row.update(extra)
    return row


def _agy_ask(step: int = 1, before: Any = ()) -> Dict[str, Any]:
    calls = [{"name": name, "args": {"CommandLine": "x"}} for name in before]
    calls.append({"name": "ask_question", "args": AGY_ARGS})
    return _agy_step(step, "PLANNER_RESPONSE", tool_calls=calls)


def _agy_result(step: int, text: str) -> Dict[str, Any]:
    return _agy_step(step, "GENERIC", content=(
        "Created At: 2026-12-11T21:35:48+01:00\nCompleted At: 2026-12-11T21:37:11+01:00\n"
        "Duration: 1m23s\n" + text))


@pytest.mark.parametrize("answers,keys", [
    ([{"option": 2}, {"options": [1, 3]}], [("2", False), ("1", False), ("3", False), ("\r", False)]),
    ([{"text": "Teal"}, {"options": [1], "text": "kiwi"}],
     [("4", False), ("Teal", True), ("1", False), ("4", False), ("kiwi", True)]),
    ([{"skip": True}, {"skip": True}], [("\x1b", False), ("\x1b", False)]),
])
def test_agy_keystrokes_match_the_probed_picker(answers, keys):
    assert agy_question.answer_keystrokes(AGY_ARGS["questions"], answers) == keys


def test_agy_malformed_answer_builds_no_keys():
    with pytest.raises(ValueError, match="out of range"):
        agy_question.answer_keystrokes(AGY_ARGS["questions"], [{"option": 4}, {"skip": True}])
    with pytest.raises(ValueError, match="pick at least one"):
        agy_question.answer_keystrokes(AGY_ARGS["questions"], [{"option": 1}, {"options": []}])


def test_agy_entries_carry_the_question_recommended_and_answers():
    rows = [_agy_ask(), _agy_result(2, "A1: Red\nA2: Apple, kiwi")]
    entries = st.antigravity_entries([(i * 10, json.dumps(r)) for i, r in enumerate(rows)])
    (call,) = entries
    assert call["call_id"] == "agy-1-0"
    assert call["questions"][0]["options"][0] == {"label": "Green", "description": "", "recommended": True}
    assert call["questions"][1]["multiSelect"] is True
    assert call["answers"] == {"Pick a color": "Red", "Pick fruits": "Apple, kiwi"}
    # A skipped question has no answer; a recommended pick loses its prefix.
    rows[1] = _agy_result(2, "A1: (Recommended) Green\nA2: User Skipped")
    (call,) = st.antigravity_entries([(i * 10, json.dumps(r)) for i, r in enumerate(rows)])
    assert call["answers"] == {"Pick a color": "Green"}


def test_agy_flat_file_double_encoded_questions_still_read():
    flat = _agy_step(1, "PLANNER_RESPONSE", tool_calls=[
        {"name": "ask_question", "args": {"questions": json.dumps(AGY_ARGS["questions"])}}])
    (call,) = st.antigravity_entries([(0, json.dumps(flat))])
    assert call["questions"][0]["question"] == "Pick a color"
    assert agy_question.pending_call([flat])["input"] == AGY_ARGS


def test_agy_pending_only_while_its_own_call_is_unanswered(tmp_path: Path):
    path = _jsonl(tmp_path / "t.jsonl", [_agy_ask(step=1)])
    assert _pending(path) == {
        "id": "agy-1-0", "name": "ask_question", "input": AGY_ARGS}
    _jsonl(path, [_agy_ask(step=1), _agy_result(2, "A1: Red\nA2: Pear")])
    assert _pending(path) is None
    # An earlier call in the same step still running: not asked yet.
    _jsonl(path, [_agy_ask(step=1, before=["run_command"])])
    assert _pending(path) is None
    _jsonl(path, [_agy_ask(step=1, before=["run_command"]), _agy_result(2, "ok"),
                  _agy_step(3, "EPHEMERAL_MESSAGE", source="SYSTEM", content="reminder")])
    assert _pending(path)["id"] == "agy-1-1"


def test_agy_open_question_reads_awaiting_decision_on_the_board(tmp_path: Path):
    """agy stamps `working` for the whole turn, so the log lifts it."""
    from datetime import datetime, timezone

    from src.board.cards import card_status as cs
    from src.board.live.sessions import derive_card_status

    path = _jsonl(tmp_path / "t.jsonl", [_agy_ask()])
    row = {"status": "working", "agent": "antigravity", "transcript_path": str(path),
           "updated_at": "2026-12-11T20:35:40Z"}
    now = datetime(2026, 12, 11, 20, 36, tzinfo=timezone.utc)
    status, _ = derive_card_status(row, None, now=now, project="p", active_repos=frozenset())
    assert status == cs.AWAITING_DECISION
    _jsonl(path, [_agy_ask(), _agy_result(2, "A1: Red\nA2: Pear")])
    status, _ = derive_card_status(row, None, now=now, project="p", active_repos=frozenset())
    assert status == cs.WORKING


def test_agy_answer_route_types_the_agy_keys(answer_client):
    client, session, path, typed = answer_client
    session.list_sessions.return_value = [_live(agent="antigravity")]
    _jsonl(path, [_agy_ask()])
    r = _post(client, {"tool_use_id": "agy-1-0", "answers": [{"skip": True}, {"options": [2]}]})
    assert r.status_code == 200, r.text
    assert typed == [("s1", [("\x1b", False), ("2", False), ("\r", False)])]
    r = _post(client, {"tool_use_id": "agy-9-0", "answers": [{"option": 1}, {"skip": True}]})
    assert r.status_code == 409


def test_the_field_limit_is_the_answer_routes_limit() -> None:
    """The fields name the answer routes' ceiling, so what a field takes can
    always be sent."""
    import re

    from src import ask_user_question

    js = Path(__file__).resolve().parents[3] / "app" / "webapp" / "static" / "board" / "answer-item.js"
    found = re.search(r"export const ANSWER_TEXT_MAX = (\d+);", js.read_text(encoding="utf-8"))
    assert found and int(found.group(1)) == ask_user_question.FREE_TEXT_MAX


@pytest.mark.parametrize("length", [3_000, 20_000])
def test_a_long_answer_is_typed_whole_through_the_route(answer_client, length):
    client, _, path, typed = answer_client
    _jsonl(path, [_ask("t1", [COLOUR])])
    text = ("a line of an answer\n" * 1_200)[: length - 3] + "END"
    r = _post(client, {"tool_use_id": "t1", "answers": [{"text": text}]})
    assert r.status_code == 200, r.text
    assert typed == [("s1", [("4", False), (text, True)])]

"""Copilot's ``ask_user``: the captured event shapes as the Chat pane's question
card, the form on the screen, and the ``/answer`` route against a fake of
Copilot's form.

``copilot_ask_user.jsonl`` is what Copilot CLI 1.0.117 wrote for throwaway
questions (answered, declined, cancelled, an empty form, an autopilot decline).
The screens are the ones it painted; the long-list screen is 1.0.121's.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List

import pytest

from src.board.live.pending_decision import pending_decision_in
from src.board.live.transcript import ExchangeTail
from src.session_view.reading import transcript as st
from src.session_view.screen import copilot_ask as ask
from src.session_view.screen import copilot_ask_screen as ask_form
from tests._pc_trust import treat_testclient_as_pc

CAPTURE = Path(__file__).resolve().parents[2] / "fixtures" / "copilot_ask_user.jsonl"


def _events() -> List[Dict[str, Any]]:
    return [json.loads(line) for line in CAPTURE.read_text(encoding="utf-8").splitlines()]


_NINE_LABELS = tuple(f"{i}. {text}" for i, text in enumerate((
    "Add regression tests for the parser so the quoting bug cannot come back unnoticed",
    "Update the readme with the new setup steps and the two environment variables",
    "Rename the storage module so its name says what it actually holds today",
    "Remove the dead code paths left behind after the migration to the new client",
    "Tighten the type hints on the public functions in the service layer",
    "Add logging around the retry loop so the next failure can be diagnosed",
    "Refresh the architecture diagram to include the new background worker",
    "Bump the pinned dependencies and re-run the whole test suite",
    "Write a short note describing the decision and why the other option lost"), 1))
# A list longer than a small terminal; the first and last defaults start ticked.
_NINE = {"type": "tool.execution_start", "data": {
    "toolCallId": "call_nine", "toolName": "ask_user", "arguments": {
        "message": "Several follow-ups are independent of one another.\n"
                   "Tell me which ones to do now; anything you leave out I will note for later.",
        "requestedSchema": {"properties": {"picks": {
            "type": "array", "title": "Follow-ups", "description": "Pick any number",
            "items": {"type": "string", "enum": list(_NINE_LABELS)},
            "default": [_NINE_LABELS[0], _NINE_LABELS[8]]}}}}}}


def _form(message: str) -> ask.AskForm:
    for e in [*_events(), _NINE]:
        args = e["data"].get("arguments")
        if args and args["message"] == message:
            return ask.form_from_arguments(args)
    raise AssertionError(message)


def _entries(events: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    return st.copilot_entries([(i, json.dumps(e)) for i, e in enumerate(events)])


def _tail(*events: Dict[str, Any]) -> str:
    return "\n".join(json.dumps(e) for e in events)


# --- the card ----------------------------------------------------------------


def test_entries_carry_the_question_card_and_its_answers():
    calls = {e["call_id"]: e for e in _entries(_events()) if e.get("call_id")}
    assert sorted(calls) == ["call_1", "call_2", "call_3", "call_4", "call_5", "call_7"]
    fruit = calls["call_1"]
    assert fruit["questions"] == [{
        "question": "Pick a fruit", "header": "Fruit", "multiSelect": False,
        "options": [{"label": x, "description": ""} for x in ("Red apple", "Yellow banana", "Dark cherry")],
    }]
    assert fruit["answers"] == {"Pick a fruit": "kiwi 2"}
    assert calls["call_2"]["questions"][0]["multiSelect"] is True
    assert calls["call_2"]["answers"] == {"Pick sides": "Rice, Fries, salted, plain"}
    lunch = calls["call_3"]
    assert lunch["ask_message"] == "Plan lunch"
    assert [q["question"] for q in lunch["questions"]] == ["Dish", "Sides", "Spicy", "Notes", "People"]
    assert [len(q["options"]) for q in lunch["questions"]] == [2, 2, 2, 0, 0]
    assert lunch["answers"] == {"Dish": "Soup", "Spicy": "Yes", "Notes": "two words", "People": "4"}
    # Declined, cancelled, autopilot: a result and no answers, so the card reads dismissed.
    for call_id in ("call_4", "call_5", "call_7"):
        assert calls[call_id]["result"] and "answers" not in calls[call_id]


def test_a_form_the_card_cannot_draw_and_a_sub_agents_question_stay_tool_rows():
    plain = [e for e in _entries(_events()) if e["kind"] == "tool_call" and "call_id" not in e]
    assert len(plain) == 1 and "questions" not in plain[0], "only the empty form keeps its row"
    event = _events()[0]
    event["data"]["parentToolCallId"] = "call_task"
    (entry,) = _entries([event])
    assert "questions" not in entry and "call_id" not in entry


def test_a_result_whose_call_is_on_an_earlier_page_still_carries_the_answer():
    (result,) = _entries(_events()[1:3])
    assert result["kind"] == "tool_result" and result["tool_use_id"] == "call_1"
    assert result["answers"] == {"Pick a fruit": "kiwi 2"}


@pytest.mark.parametrize("props", [
    {},
    {"a": {"type": "object"}},
    {"a": {"type": "string", "enum": []}},
    {"a": {"type": "string", "enum": ["x", " x "]}},
    {"a": {"type": "string", "title": "Same"}, "b": {"type": "string", "title": "Same"}},
])
def test_a_form_the_card_cannot_represent_has_no_fields(props):
    form = ask.form_from_arguments({"message": "Which?", "requestedSchema": {"properties": props}})
    assert form == ask.AskForm("Which?") and ask.questions_for_card(form) is None
    with pytest.raises(ask.AnswerError, match="only be answered in the terminal"):
        ask.targets(form, [])


# --- which call is waiting ---------------------------------------------------


def test_only_one_unanswered_call_of_the_session_itself_is_pending(tmp_path):
    start, response, done = _events()[:3]
    other = _events()[3]

    def pending(*events):
        path = tmp_path / "events.jsonl"
        path.write_text(_tail(*events), encoding="utf-8")
        return pending_decision_in(ExchangeTail(path))

    assert pending(start, response)["id"] == "call_1"
    assert pending(start, response)["name"] == "ask_user"
    assert pending(start, response, done) is None
    assert pending(start, other) is None, "which one is on screen is not known"
    assert pending(start, {"type": "user.message", "data": {"content": "go on"}}) is None
    assert pending(start, {"type": "abort", "data": {}}) is None
    start["data"]["parentToolCallId"] = "call_task"
    assert pending(start) is None


@pytest.mark.parametrize("message, answers, why", [
    ("Pick a fruit", [], "expected 1"),
    ("Pick a fruit", ["x"], "not an object"),
    ("Pick a fruit", [{}], "pick one option"),
    ("Pick a fruit", [{"option": 1, "text": "x"}], "pick one option"),
    ("Pick a fruit", [{"option": 4}], "out of range"),
    ("Pick a fruit", [{"option": True}], "out of range"),
    ("Pick a fruit", [{"text": " \x1b "}], "empty"),
    ("Pick a fruit", [{"text": "x" * 20_001}], "over 20000"),
    ("Pick sides", [{}], "at least one"),
    ("Pick sides", [{"options": [1, 1]}], "out of range"),
    ("Plan lunch", [{"option": 1}, {"options": [1]}, {"option": 1}, {}, {"text": "many"}], "a number"),
])
def test_a_malformed_answer_is_refused_before_a_key_is_built(message, answers, why):
    with pytest.raises(ask.AnswerError, match=why):
        ask.targets(_form(message), answers)


# --- reading the screen ------------------------------------------------------

_SINGLE = """\
 ○ Asking user Pick a fruit                                         17s ┃
────────────────────────────────────────────────────────────
 Copilot needs information.
 Pick a fruit
 Fruit:
 Which fruit
   Red apple
 ❯ Yellow banana
   Dark cherry
   Other (type your answer)
 ↑/↓ select · enter accept · ctrl+d decline · esc cancel
────────────────────────────────────────────────────────────"""

_MULTI_OTHER = """\
 Copilot needs information.
 Pick sides
 Sides:
   ✓ Fries, salted
   ✓ Rice
 ❯ • Other (type your answer below)
 ↑/↓ select · space toggle · enter accept · ctrl+d decline · esc cancel
────────────────────────────────────────────────────────────
────────────────────────────────────────────────────────────
❯ plain
────────────────────────────────────────────────────────────"""

_NOTES = """\
 Copilot needs information.
 Plan lunch
  Dish   Sides   Spicy  [Notes]  People
 Notes
 ──────────────────────────────────────────────
 ❯ two words that
   wrap
 ──────────────────────────────────────────────
 enter accept · tab next · shift+tab prev · ctrl+d decline · esc clear
────────────────────────────────────────────────"""


def test_the_form_is_read_off_the_screen():
    def read(text, form, i=0):
        return ask_form.read_form(text.splitlines(), form, i)

    assert read(_SINGLE, _form("Pick a fruit")) == ask_form.Screen(cursor=1)
    assert read(_MULTI_OTHER, _form("Pick sides")) == ask_form.Screen(
        cursor=2, ticked=frozenset({0, 1}), box="plain")
    assert read(_NOTES, _form("Plan lunch"), 3) == ask_form.Screen(box="twowordsthatwrap")


@pytest.mark.parametrize("screen, form, index", [
    ("", "Pick a fruit", 0),
    (_SINGLE.replace("   Dark cherry\n", ""), "Pick a fruit", 0),          # a gap in the list
    (_SINGLE.replace("Dark cherry", "Dark plum"), "Pick a fruit", 0),      # another list
    (_SINGLE.replace("   Red", " ❯ Red"), "Pick a fruit", 0),              # mid-repaint
    (_SINGLE, "Pick sides", 0),
    (_NOTES, "Plan lunch", 0),                                             # another tab
    (_SINGLE.split(" ↑/↓")[0], "Pick a fruit", 0),                         # no hint line
])
def test_a_screen_that_does_not_plainly_show_the_field_is_none(screen, form, index):
    assert ask_form.read_form(screen.splitlines(), _form(form), index) is None


# --- the route, against a fake of Copilot's form -----------------------------


def _box_rows(text: str) -> List[str]:
    """The box shows the end of its text: four rows."""
    rows = [line[-120:] for line in text.split("\n")][-4:]
    return [f"❯ {rows[0]}", *(f"  {row}" for row in rows[1:])]


class _Terminal:
    """Copilot's form as probed: keys in, screen out. ``accepted`` is what it
    would hand the agent, by field key, once the last Enter lands."""

    def __init__(self, form: ask.AskForm) -> None:
        self.form = form
        self.at = 0
        self.accepted: Any = None
        self.writes: List[str] = []
        self.keys_dropped = False
        self.enters_dropped = 0  # Enters the form takes no notice of
        self.window = 0  # list rows that fit; 0 = all of them
        self.rows = 0  # screen rows, the bottom ones kept; 0 = all of them
        self.cursor, self.ticked, self.box = [], [], []
        for f in form.fields:
            picks = [f.values.index(v) for v in f.values
                     if v == f.default or (isinstance(f.default, list) and v in f.default)]
            self.cursor.append(picks[0] if picks and f.kind == ask.SINGLE else 0)
            self.ticked.append(set(picks) if f.kind == ask.MULTI else set())
            self.box.append(str(f.default or "") if not f.labels else "")

    def lines(self) -> List[str]:
        if self.accepted is not None:
            return ["❯ "]
        f, rule = self.form.fields[self.at], "─" * 60
        out = ["some output", " Copilot needs information.", f" {self.form.message}"]
        if len(self.form.fields) > 1:
            out.append("".join(f"[{x.title}]" if x is f else f" {x.title} " for x in self.form.fields))
        if not f.labels:
            return out + [f" {f.title}", f" {rule}", *_box_rows(self.box[self.at]), f" {rule}",
                          " enter accept · ctrl+d decline · esc cancel", rule]
        out.append(f" {f.title}:")
        every = (*f.labels, "Other (type your answer)")
        # The first page, then whatever ends on the cursor's row.
        first = max(0, self.cursor[self.at] - self.window + 1) if self.window else 0
        for i, label in list(enumerate(every))[first:first + (self.window or len(every))]:
            tick = ("✓ " if i in self.ticked[self.at] else "• ") if f.kind == ask.MULTI else ""
            default = f.kind == ask.SINGLE and i < len(f.values) and f.values[i] == f.default
            mark = "❯" if i == self.cursor[self.at] else "✓" if default else " "
            out.append(f" {mark} {tick}{label}")
        out += [" ↑/↓ select · enter accept · ctrl+d decline · esc cancel", rule]
        if self.cursor[self.at] == len(f.labels):
            out += [rule, *_box_rows(self.box[self.at] or "Type your answer..."), rule]
        return out[-self.rows:] if self.rows else out

    def type(self, data: str) -> None:
        self.writes.append(data)
        if self.keys_dropped or self.accepted is not None:
            return
        for key in data:
            self._key(key)

    def _key(self, key: str) -> None:
        f, i = self.form.fields[self.at], self.at
        on_box = not f.labels or self.cursor[i] == len(f.labels)
        if key == "\r" and self.enters_dropped:
            self.enters_dropped -= 1
        elif key == "\r":
            self._enter(i)
        elif key == "\x0e":
            self.cursor[i] = min(len(f.labels), self.cursor[i] + 1)
        elif key == "\x10":
            self.cursor[i] = max(0, self.cursor[i] - 1)
        elif key == "\x15":
            self.box[i] = ""
        elif on_box:
            self.box[i] += key
        elif key == " " and f.kind == ask.MULTI:
            self.ticked[i] ^= {self.cursor[i]}

    def _enter(self, i: int) -> None:
        if i + 1 < len(self.form.fields):
            self.at += 1
            return
        self.accepted = {}
        for n, g in enumerate(self.form.fields):
            if g.kind == ask.MULTI:
                values = [g.values[r] for r in sorted(self.ticked[n])]
                self.accepted[g.key] = values + ([self.box[n]] if self.box[n] else [])
            elif not g.labels or self.cursor[n] == len(g.labels):
                self.accepted[g.key] = self.box[n]
            else:
                self.accepted[g.key] = g.values[self.cursor[n]]


@pytest.fixture
def answer(webapp_client, monkeypatch, tmp_path):
    """``answer(message, answers)`` posts to the route with that captured
    question waiting; ``.terminal`` is the fake it types into."""
    from app.webapp.routers.sessions import session_answer_copilot as copilot
    from app.webapp.routers.sessions import session_screen as router
    from src.clients import session as session_client

    treat_testclient_as_pc(monkeypatch)
    monkeypatch.setattr(copilot, "_POLL_S", 0.001)
    monkeypatch.setattr(copilot, "_SETTLE_S", 0.2)
    client = webapp_client[0]
    log = tmp_path / "events.jsonl"

    class Harness:
        kind = "pty"
        rows = 40
        reason = None
        terminal: Any = None
        shown: Any = None
        closes = False  # the log records the answer once the form takes it
        shrinks_to = 0  # rows another viewer sets after the first write

        def __call__(self, message: str, answers: Any, call_id: Any = None, settled: bool = False):
            events = [e for e in [*_events(), _NINE] if e["type"] == "tool.execution_start"
                      and e["data"]["arguments"]["message"] == message]
            done = {"type": "tool.execution_complete", "data": {"toolCallId": events[0]["data"]["toolCallId"]}}
            log.write_text(_tail(*events, *([done] if settled else [])), encoding="utf-8")
            self.terminal = self.terminal or _Terminal(_form(message))
            return client.post("/api/claude-code/sessions/s1/answer", json={
                "tool_use_id": call_id or events[0]["data"]["toolCallId"], "answers": answers})

    h = Harness()

    async def source(sid, cfg):
        if h.reason:
            return h.reason, None, None, "", "", None
        return None, "copilot", log, "copilot", "", {
            "session_id": sid, "kind": h.kind, "rows": h.rows, "cols": 53}

    def resize(port, sid, rows, cols):
        h.rows = h.terminal.rows = rows
        return {"ok": True}

    async def screen(cfg, session):
        return h.shown if h.shown is not None else h.terminal.lines()

    async def type_(port, sid, keys):
        for text, _enter in keys:
            h.terminal.type(text)
        if h.shrinks_to and len(h.terminal.writes) == 1:
            h.rows = h.terminal.rows = h.shrinks_to
        if h.closes and h.terminal.accepted is not None:
            call = json.loads(log.read_text(encoding="utf-8").splitlines()[0])["data"]["toolCallId"]
            with open(log, "a", encoding="utf-8") as handle:
                handle.write("\n" + json.dumps({"type": "tool.execution_complete", "data": {"toolCallId": call}}))

    monkeypatch.setattr(router, "resolve_source", source)
    monkeypatch.setattr(router, "_type_into_pty", type_)
    monkeypatch.setattr(copilot, "_screen", screen)
    monkeypatch.setattr(session_client, "resize", resize)
    monkeypatch.setattr(session_client, "get_session", lambda port, sid: {"rows": h.rows, "cols": 53})
    return h


@pytest.mark.parametrize("message, answers, accepted", [
    ("Pick a fruit", [{"option": 3}], {"fruit": "cherry"}),
    ("Pick a fruit", [{"option": 1}], {"fruit": "apple"}),
    ("Pick a fruit", [{"text": "kiwi 2"}], {"fruit": "kiwi 2"}),
    ("Pick sides", [{"options": [1]}], {"s": ["f"]}),                      # the default is unticked
    ("Pick sides", [{"options": [2, 1], "text": "plain"}], {"s": ["f", "r", "plain"]}),
    ("Plan lunch",
     [{"option": 1}, {"options": [2]}, {"option": 2}, {"text": ""}, {"text": "4"}],
     {"dish": "p", "sides": ["salad"], "spicy": False, "notes": "", "n": "4"}),
])
def test_an_answer_reaches_the_form(answer, message, answers, accepted):
    res = answer(message, answers)
    assert res.status_code == 200, res.text
    assert res.json()["delivered"] == "unconfirmed"
    assert answer.terminal.accepted == accepted


@pytest.mark.parametrize("message, answers, key", [
    ("Pick a fruit", [{"text": "a line of an answer\n" * 150 + "a\nb\nc\nd\nEND"}], "fruit"),
    ("Pick sides", [{"options": [1], "text": "a line of an answer\n" * 150 + "END"}], "s"),
])
def test_a_long_answer_of_several_lines_reaches_the_form(answer, message, answers, key):
    """Only the box's last rows are on screen, and short ones at that."""
    res = answer(message, answers)
    assert res.status_code == 200, res.text
    got = answer.terminal.accepted[key]
    assert (got[-1] if isinstance(got, list) else got) == answers[0]["text"]


@pytest.mark.parametrize("answers, picked", [
    ([{"options": [2, 5, 9], "text": "and the herbs"}],
     [_NINE_LABELS[1], _NINE_LABELS[4], _NINE_LABELS[8], "and the herbs"]),
    ([{"text": "none of these"}], ["none of these"]),
])
def test_a_phone_too_short_for_the_form_is_answered_and_keeps_its_size(answer, answers, picked):
    """At 12 rows the Other box pushes the list off the screen: the terminal
    is grown for the answer and given its 12 rows back afterwards."""
    message = _NINE["data"]["arguments"]["message"]
    answer.terminal = _Terminal(_form(message))
    answer.rows = answer.terminal.rows = 12
    res = answer(message, answers)
    assert res.status_code == 200, res.text
    assert answer.terminal.accepted == {"picks": picked}
    assert answer.rows == 12


def test_a_question_no_longer_waiting_types_nothing(answer):
    for res in (answer("Pick a fruit", [{"option": 1}], call_id="call_other"),
                answer("Pick a fruit", [{"option": 1}], settled=True)):
        assert res.status_code == 409 and "no longer waiting" in res.json()["detail"]
    assert answer.terminal.writes == []


def test_a_detached_session_or_a_screen_without_the_form_types_nothing(answer):
    answer.kind = "remote"
    res = answer("Pick a fruit", [{"option": 1}])
    assert res.status_code == 409 and "PC console" in res.json()["detail"]
    answer.kind, answer.shown = "pty", ["❯ ", "Interactive"]
    res = answer("Pick a fruit", [{"option": 1}])
    assert res.status_code == 409 and "answer it in the terminal" in res.json()["detail"]
    assert answer.terminal.writes == []


def test_enter_never_follows_a_write_the_screen_did_not_show(answer):
    answer.terminal = _Terminal(_form("Pick a fruit"))
    answer.terminal.keys_dropped = True
    res = answer("Pick a fruit", [{"option": 2}])
    # "partly sent" keeps the card locked rather than offering a retry.
    assert res.status_code == 502 and "partly sent" in res.json()["detail"]
    assert "Enter was not pressed" in res.json()["detail"]
    assert answer.terminal.writes == [ask_form.CURSOR_DOWN]


@pytest.mark.parametrize("dropped, status", [(0, 200), (1, 200), (2, 502)])
def test_an_enter_the_form_ignores_is_pressed_once_more(answer, dropped, status):
    answer.terminal = _Terminal(_form("Pick a fruit"))
    answer.terminal.enters_dropped, answer.closes = dropped, True
    res = answer("Pick a fruit", [{"option": 3}])
    assert res.status_code == status, res.text
    enters = [w for w in answer.terminal.writes if w == ask_form.ENTER]
    assert len(enters) == min(dropped + 1, 2)
    if status == 200:
        assert res.json()["delivered"] == "confirmed"
        assert answer.terminal.accepted == {"fruit": "cherry"}
    else:
        assert "partly sent" in res.json()["detail"] and "did not take Enter" in res.json()["detail"]


def test_two_answers_at_once_are_refused(answer):
    from app.webapp.routers.sessions import session_answer_copilot as copilot

    copilot._answering.add("s1")
    try:
        res = answer("Pick a fruit", [{"option": 1}])
    finally:
        copilot._answering.discard("s1")
    assert res.status_code == 409 and "already being answered" in res.json()["detail"]
    assert answer.terminal.writes == []


def test_a_socket_that_fails_first_says_nothing_was_sent(answer, monkeypatch):
    from app.webapp.routers.sessions import session_screen as router

    async def broken(port, sid, keys):
        raise router._PartialAnswer(0, 1, "terminal socket failed")

    monkeypatch.setattr(router, "_type_into_pty", broken)
    res = answer("Pick a fruit", [{"option": 2}])
    assert res.status_code == 502 and "nothing reached" in res.json()["detail"]

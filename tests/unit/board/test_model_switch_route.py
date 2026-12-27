"""``POST /api/claude-code/sessions/{sid}/model``: the Chat view's model chip
switching a live session's model through the agent's own ``/model`` command.
The route refuses what it can, stores a job and replies; the job's worker types
the switch (the tests run it themselves, as the Board answer tests do).

The PTY is a recorder that repaints the capture the way the probed terminals
did (``tests/unit/sessions/test_model_switch.py`` holds the screens), and the
Claude transcript is a real file the fake terminal appends to."""

from __future__ import annotations

import asyncio
import json
from typing import Any, Dict, List

import pytest

from tests.unit.board.test_plan_picker import PLAN_MODE, _live, _screen, picker_client  # noqa: F401
from tests.unit.sessions.test_model_switch import AFTER, DIALOG, PICKER

UP = "\x1b[A"
# The picker's cursor sits on Sonnet: two rows up to Opus, then its session-only key.
PICK_OPUS = [(UP, False), (UP, False), ("s", False)]


def _answer(model: str) -> str:
    return json.dumps({"type": "assistant", "message": {"model": model, "content": []}}) + "\n"


def _set_model(name: str) -> str:
    content = f"<local-command-stdout>Set model to `{name}` for this session only</local-command-stdout>"
    return json.dumps({"type": "user", "message": {"role": "user", "content": content}}) + "\n"


@pytest.fixture
def switch_client(picker_client, monkeypatch, tmp_path):
    """picker_client with a clock only the waits move, a Claude transcript on Sonnet, and a
    terminal that answers ``/model`` with ``state["picker"]``. A pick there
    shows the "Switch model?" dialog when ``state["history"]`` (a
    conversation the switch must re-read) and applies at once otherwise."""
    from app.webapp.routers.sessions import session_model_switch as router

    client, session, _show, typed = picker_client
    _HELD.clear()
    # The test client ends each request's loop with the request, which would
    # cancel the worker wherever it got to: the test runs it, in _switch.
    monkeypatch.setattr(router, "_start_model_switch", lambda *args: _HELD.append(args))
    now = [0.0]

    async def tick(seconds):
        now[0] += seconds

    monkeypatch.setattr(router, "_clock", lambda: now[0])
    monkeypatch.setattr(router, "_sleep", tick)
    capture = tmp_path / "s1.transcript"
    transcript = tmp_path / "convo.jsonl"
    transcript.write_text(_answer("claude-sonnet-5-5"), encoding="utf-8")
    state: Dict[str, Any] = {"history": True, "applies": True, "dialog": DIALOG, "picker": PICKER}

    def paint(lines: List[str]) -> None:
        capture.write_text("\r\n".join(lines), encoding="utf-8")

    def apply(name: str) -> None:
        if state["applies"]:
            with transcript.open("a", encoding="utf-8") as fh:
                fh.write(_set_model(name))
        paint(state.get("after", AFTER))

    async def fake_resolve(sid, cfg, steps=None):
        live = session.list_sessions.return_value
        row = next((s for s in live if s["session_id"] == sid), None)
        if row is None:
            return "session_not_found", None, None, "", "", None
        if "no_transcript" in state:
            return "no_transcript", None, None, "claude", state["no_transcript"], row
        return None, "claude", transcript, "claude", "", row

    async def fake_pty(port, sid, keys):
        typed.append((sid, keys))
        if keys == [("/model", True)]:
            paint(state["picker"])
        elif keys == state.get("pick_keys", PICK_OPUS):
            paint(state["dialog"]) if state["history"] else apply("Opus 5.5")
        elif keys == [("\x1b", False)]:
            paint(AFTER[:1] + ["  ⎿  Kept model as Sonnet 5.5"])
        elif keys == [("1", False)]:
            apply("Opus 5.5")
        elif keys == [("/model gpt-6-luna", True)] and state["applies"]:
            session.list_sessions.return_value = [
                {**_live(agent="codex"), "live_title": "proj | GPT-6-Luna"}
            ]

    monkeypatch.setattr(router, "resolve_source", fake_resolve)
    monkeypatch.setattr(router, "_type_into_pty", fake_pty)
    paint(["❯"])
    return client, session, paint, typed, state


_HELD: List[Any] = []
_KEY = "switch-key-0001"


def _post(client, model: Any = "opus", key: Any = _KEY):
    return client.post("/api/claude-code/sessions/s1/model", json={"model": model, "key": key})


def _switch(client, model: Any = "opus") -> Dict[str, Any]:
    """Post a switch, run the worker it started, and say how its job ended."""
    from app.webapp.routers.sessions import session_model_switch as router
    from src.board.cards import answer_jobs

    r = _post(client, model)
    assert r.status_code == 200, r.text
    assert r.json()["job"]["state"] == "received"
    for args in list(_HELD):
        asyncio.run(router._run_model_switch(*args))
    _HELD.clear()
    job = answer_jobs.get(_KEY)
    outcome = {"done": "switched"}.get(job["state"], job["state"])
    return {"outcome": outcome, "model": job["label"], "detail": job["reason"] or None}


def test_the_switch_route_is_passkey_gated():
    from src.middleware import _terminal_guard_level
    assert _terminal_guard_level("/api/claude-code/sessions/abc/model") == "passkey"


def test_a_claude_switch_picks_for_this_session_only_then_confirms_the_dialog(switch_client):
    """Claude's own ``/model <id>`` would save the pick as the default for
    every new session: the switch takes the picker's session-only key."""
    client, _, _, typed, _ = switch_client
    assert _switch(client) == {"outcome": "switched", "model": "Opus", "detail": None}
    assert [keys for _sid, keys in typed] == [[("/model", True)], PICK_OPUS, [("1", False)]]


def test_a_claude_switch_with_no_history_is_switched_with_no_dialog(switch_client):
    client, _, _, typed, state = switch_client
    state["history"] = False
    body = _switch(client)
    assert body["outcome"] == "switched"
    assert [keys for _sid, keys in typed] == [[("/model", True)], PICK_OPUS]


def test_a_picker_with_no_session_only_key_is_closed_unpicked(switch_client):
    """A build whose picker only offers Enter would save the default: the
    picker is closed with Esc and the reason reaches the sheet."""
    client, _, _, typed, state = switch_client
    state["picker"] = PICKER[:-1] + ["  Enter to confirm · Esc to exit"]
    body = _switch(client)
    assert body["outcome"] == "unconfirmed" and "default is unchanged" in body["detail"]
    assert [keys for _sid, keys in typed] == [[("/model", True)], [("\x1b", False)]]


def test_a_picker_that_never_opens_says_so(switch_client):
    client, _, _, typed, state = switch_client
    state["picker"] = ["❯"]
    body = _switch(client)
    assert body["outcome"] == "unconfirmed" and "never opened" in body["detail"]
    assert [keys for _sid, keys in typed] == [[("/model", True)]]


def test_a_picker_that_never_opens_leaves_no_command_typed_in_the_prompt(switch_client):
    client, _, _, typed, state = switch_client
    state["picker"] = ["❯ /model"]
    body = _switch(client)
    assert body["outcome"] == "unconfirmed" and "never opened" in body["detail"]
    assert [keys for _sid, keys in typed] == [[("/model", True)], [("\x1b", False), ("\x15", False)]]


def test_a_phone_width_picker_is_switched_session_only(switch_client):
    """The footer wraps on a phone terminal; the switch still takes ``s``."""
    from tests.unit.sessions.test_model_switch import PICKER_NARROW
    client, _, _, typed, state = switch_client
    state["picker"] = PICKER_NARROW
    state["history"] = False
    # Cursor on Default (row 1): one down to Opus, then the session-only key.
    state["pick_keys"] = [("\x1b[B", False), ("s", False)]
    body = _switch(client)
    assert body["outcome"] == "switched"
    assert [keys for _sid, keys in typed][1] == [("\x1b[B", False), ("s", False)]


def test_a_switch_the_transcript_never_reports_is_not_confirmed(switch_client):
    client, _, _, _, state = switch_client
    state["applies"] = False
    body = _switch(client)
    assert body["outcome"] == "unconfirmed" and body["model"] == "Opus"
    assert "didn't report" in body["detail"]


def test_a_dialog_for_another_model_is_left_for_the_terminal(switch_client):
    client, _, _, typed, state = switch_client
    state["dialog"] = [line.replace("Opus 5.5", "Fable 5.2") for line in DIALOG]
    body = _switch(client)
    assert body["outcome"] == "unconfirmed" and "Fable 5.2" in body["detail"]
    assert [keys for _sid, keys in typed] == [[("/model", True)], PICK_OPUS]


def test_the_model_already_running_types_nothing(switch_client):
    client, _, _, typed, _ = switch_client
    body = _switch(client, "sonnet")
    assert body["outcome"] == "switched" and body["model"] == "Sonnet"
    assert typed == []


@pytest.mark.parametrize("why,history", [
    ("no_conversation_file", False),
    ("not_written_since_start", False),
    ("folder_shared", True),
    ("row", False),
])
def test_a_session_with_no_transcript_yet_is_confirmed_from_the_screen(switch_client, why, history):
    """A session with no prompt sent has no transcript: the switch is typed
    all the same, and Claude's own line under ``/model`` confirms it."""
    client, _, _, typed, state = switch_client
    state.update(no_transcript=why, history=history)
    body = _switch(client)
    assert body["outcome"] == "switched"
    assert [keys for _sid, keys in typed][:2] == [[("/model", True)], PICK_OPUS]
    assert ([("1", False)] in [keys for _sid, keys in typed]) is history


def test_no_transcript_and_a_silent_screen_is_not_confirmed(switch_client):
    client, _, _, typed, state = switch_client
    state.update(no_transcript="no_conversation_file", history=False, applies=False,
                 after=["❯ /model", "  ⎿  Kept model as Sonnet 5.5"])
    body = _switch(client)
    assert body["outcome"] == "unconfirmed"
    assert "no transcript for this session yet" in body["detail"]
    assert len(typed) == 2


@pytest.mark.parametrize("why", [
    "no_dir_or_start",
    "projects_unreadable",
    "not_written_since_start; resume_id title_disproved",
])
def test_a_transcript_that_cannot_be_resolved_types_nothing(switch_client, why):
    client, _, _, typed, state = switch_client
    state["no_transcript"] = why
    r = _post(client)
    assert r.status_code == 409 and "can't read this session's transcript" in r.json()["detail"]
    assert typed == []


@pytest.mark.parametrize("screen,why", [
    (lambda: _screen(PLAN_MODE), "plan"),
    (lambda: DIALOG, "model"),
    (lambda: PICKER, "model"),
])
def test_nothing_is_typed_while_the_terminal_waits_on_something_else(switch_client, screen, why):
    client, _, paint, typed, _ = switch_client
    paint(screen())
    r = _post(client)
    assert r.status_code == 409 and why in r.json()["detail"]
    assert typed == []


def test_a_codex_switch_is_confirmed_by_the_window_title(switch_client):
    client, session, _, typed, _ = switch_client
    session.list_sessions.return_value = [{**_live(agent="codex"), "live_title": "proj | GPT-5.6-Terra"}]
    assert _switch(client, "gpt-6-luna") == {"outcome": "switched", "model": "Luna", "detail": None}
    assert [keys for _sid, keys in typed] == [[("/model gpt-6-luna", True)]]


def test_a_codex_title_that_never_changes_is_not_confirmed(switch_client):
    client, session, _, _, state = switch_client
    state["applies"] = False
    session.list_sessions.return_value = [{**_live(agent="codex"), "live_title": "proj | GPT-5.6-Terra"}]
    assert _switch(client, "gpt-6-luna")["outcome"] == "unconfirmed"


@pytest.mark.parametrize("live,model,status,detail", [
    (_live(agent="pi"), "opus", 409, "can't switch model"),
    (_live(kind="remote"), "opus", 409, "detached"),
    (_live(), "gpt-6-luna", 400, "model must be"),
    (_live(), None, 400, "model must be"),
])
def test_a_switch_that_cannot_be_driven_types_nothing(switch_client, live, model, status, detail):
    client, session, _, typed, _ = switch_client
    session.list_sessions.return_value = [live]
    r = _post(client, model)
    assert r.status_code == status and detail in r.json()["detail"]
    assert typed == []


def test_a_gone_session_and_an_unreachable_host_are_told_apart(switch_client):
    from src.clients.session import SessionHostError

    client, session, _, typed, _ = switch_client
    session.list_sessions.return_value = []
    assert _post(client).status_code == 409
    session.list_sessions.side_effect = SessionHostError("timed out")
    assert _post(client).status_code == 503
    assert typed == []


def test_the_switch_is_audited_without_the_conversation(switch_client, monkeypatch):
    from src import audit

    client, _, _, _, _ = switch_client
    logged: List[Any] = []
    monkeypatch.setattr(audit, "session_log", lambda sid, event, **kw: logged.append((sid, event, kw)))
    _switch(client)
    assert logged == [("s1", "model_switch", {"agent": "claude", "model": "opus",
                                              "confirmed_dialog": True, "reason": "switched"})]



def test_nothing_is_typed_while_claude_is_mid_turn(switch_client):
    """A /model typed mid-turn queues behind the turn, and its dialog would
    then wait on the terminal with nobody to answer it."""
    client, session, _, typed, _ = switch_client
    session.list_sessions.return_value = [{**_live(), "live_title": "\u2810 Fixing the login"}]
    r = _post(client)
    assert r.status_code == 409 and "working" in r.json()["detail"]
    assert typed == []


def test_the_switch_is_accepted_before_anything_is_typed(switch_client):
    """The reply is the stored job, at once: the worker has not typed a key and
    the session still shows the model it had."""
    from src.board.cards import answer_jobs

    client, _, _, typed, _ = switch_client
    r = _post(client)
    assert r.status_code == 200
    job = r.json()["job"]
    assert (job["key"], job["state"], job["label"]) == (_KEY, "received", "Opus")
    assert "payload" not in job
    assert typed == [] and len(_HELD) == 1
    assert answer_jobs.model_switches()["s1"]["key"] == _KEY


def test_a_resubmitted_key_types_the_switch_once(switch_client):
    """Both requests may start a worker, but a job is claimed once."""
    from app.webapp.routers.sessions import session_model_switch as router

    client, _, _, typed, _ = switch_client
    assert _post(client).status_code == 200
    assert _post(client).status_code == 200
    for args in list(_HELD):
        asyncio.run(router._run_model_switch(*args))
    assert [keys for _sid, keys in typed] == [[("/model", True)], PICK_OPUS, [("1", False)]]


def test_a_session_already_switching_refuses_another_switch(switch_client):
    client, _, _, _, _ = switch_client
    assert _post(client).status_code == 200
    r = _post(client, "sonnet", key="switch-key-0002")
    assert r.status_code == 409 and "Already switching to Opus" in r.json()["detail"]
    assert len(_HELD) == 1


@pytest.mark.parametrize("key", [None, "short", "has spaces in it", 7])
def test_a_switch_without_a_usable_key_is_refused_and_stores_nothing(switch_client, key):
    from src.board.cards import answer_jobs

    client, _, _, typed, _ = switch_client
    r = _post(client, key=key)
    assert r.status_code == 400 and "key" in r.json()["detail"]
    assert typed == [] and _HELD == [] and answer_jobs.model_switches() == {}


def test_every_refusal_stores_no_job(switch_client):
    """409s and 400s answer before the job is stored, so nothing is waiting."""
    from src.board.cards import answer_jobs

    client, session, paint, typed, state = switch_client
    paint(DIALOG)
    assert _post(client).status_code == 409
    paint(["❯"])
    state["no_transcript"] = "no_dir_or_start"
    assert _post(client).status_code == 409
    del state["no_transcript"]
    session.list_sessions.return_value = [{**_live(), "live_title": "⠐ Fixing the login"}]
    assert _post(client).status_code == 409
    session.list_sessions.return_value = [_live()]
    assert _post(client, "gpt-6-luna").status_code == 400
    assert typed == [] and _HELD == [] and answer_jobs.get(_KEY) is None


def test_a_switch_the_agent_never_reports_ends_unconfirmed_with_its_reason_on_the_row(switch_client):
    from src.board.cards import answer_jobs

    client, _, _, _, state = switch_client
    state["applies"] = False
    assert _post(client).status_code == 200
    # While the worker has not run, the row says the switch is under way.
    assert answer_jobs.model_switches()["s1"]["state"] == "received"
    body = _switch(client)
    assert body["outcome"] == "unconfirmed" and "didn't report" in body["detail"]
    shown = answer_jobs.model_switches()["s1"]
    assert shown["state"] == "unconfirmed" and "didn't report" in shown["reason"]


def test_a_landed_switch_leaves_the_row_with_the_new_model(switch_client):
    from src.board.cards import answer_jobs
    from src.session_model import _SWITCHED

    client, _, _, _, _ = switch_client
    _SWITCHED.pop("s1", None)
    assert _switch(client)["outcome"] == "switched"
    assert _SWITCHED["s1"] == "Opus"
    assert answer_jobs.get(_KEY)["state"] == "done" and answer_jobs.model_switches() == {}
    _SWITCHED.pop("s1", None)


def test_a_switch_that_reached_no_key_fails_and_one_cut_part_way_is_unconfirmed(switch_client, monkeypatch):
    from app.webapp.routers.sessions import session_model_switch as router

    client, _, _, _, _ = switch_client
    for sent, state_name in ((0, "failed"), (1, "unconfirmed")):
        async def broken(port, sid, keys, _sent=sent):
            raise router._PartialAnswer(_sent, 3, "socket closed")

        monkeypatch.setattr(router, "_type_into_pty", broken)
        _HELD.clear()
        assert _post(client, key=f"switch-key-{sent}00000").status_code == 200
        for args in list(_HELD):
            asyncio.run(router._run_model_switch(*args))
        from src.board.cards import answer_jobs
        job = answer_jobs.get(f"switch-key-{sent}00000")
        assert job["state"] == state_name, job
        assert ("nothing reached" if sent == 0 else "partly sent") in job["reason"]


def test_the_sessions_list_carries_the_switch_for_the_chip(switch_client):
    client, _, _, _, _ = switch_client
    rows = client.get("/api/claude-code/sessions").json()["sessions"]
    assert rows[0]["model_switch"] is None
    assert _post(client).status_code == 200
    row = client.get("/api/claude-code/sessions").json()["sessions"][0]
    assert (row["model_switch"]["key"], row["model_switch"]["state"]) == (_KEY, "received")


def test_a_model_switch_is_not_listed_on_the_boards_answer_sheet(switch_client):
    client, _, _, _, _ = switch_client
    assert _post(client).status_code == 200
    assert client.get("/api/board").json()["answer_jobs"] == []

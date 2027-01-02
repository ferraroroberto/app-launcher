"""The Board's answered marks on the chief's plan, shared by every device.

A question stays answered while the chief rewrites its plan for other things,
a second answer to it is never sent, and the app never writes the plan file.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from src.board.cards import answer_jobs
from src.chief.planning import answers as chief_answers
from tests._pc_trust import treat_testclient_as_pc


def _write_plan(path: Path, updated_at: str) -> str:
    text = json.dumps({
        "version": 1, "updated_at": updated_at, "lanes": [],
        "queue": [{"repo": "app-launcher", "ref": "#1487", "title": "marks", "status": "building"}],
        "waiting_on_roberto": [
            {"id": "q-plans", "text": "Approve the plans?"},
            {"text": "Remember the last tab?"},
        ],
    })
    path.write_text(text, encoding="utf-8")
    return text


@pytest.fixture
def _bypass_gate(monkeypatch):
    """Treat the TestClient host as loopback so the route logic runs (the
    passkey gate itself is pinned by test_answered_route_is_passkey_gated)."""
    treat_testclient_as_pc(monkeypatch)


def test_answered_route_is_passkey_gated(webapp_client):
    from src.middleware import _terminal_guard_level
    assert _terminal_guard_level("/api/board/chief/answered") == "passkey"
    client, _, _ = webapp_client
    resp = client.post("/api/board/chief/answered", json={"updated_at": "", "ids": ["0"]})
    assert resp.status_code == 403
    assert not chief_answers.CHIEF_ANSWERED_FILE.exists()


def test_two_clients_share_the_marks_across_plan_rewrites(webapp_client, _bypass_gate):
    client_a, app, _ = webapp_client
    client_b = TestClient(app)
    plan_file = Path(app.state.webapp_config.chief_plan_file)
    plan_text = _write_plan(plan_file, "2026-10-10T09:00:00Z")

    assert client_b.get("/api/board/chief-plan").json()["answered"] == []

    # Device A answers the first question.
    resp = client_a.post("/api/board/chief/answered", json={
        "updated_at": "2026-10-10T09:00:00Z", "ids": ["q-plans"],
    })
    assert resp.status_code == 200
    assert resp.json() == {
        "recorded": True, "updated_at": "2026-10-10T09:00:00Z", "answered": ["q-plans"],
    }
    # Device B sees it on its next poll, and adds the second; both now agree.
    assert client_b.get("/api/board/chief-plan").json()["answered"] == ["q-plans"]
    resp = client_b.post("/api/board/chief/answered", json={
        "updated_at": "2026-10-10T09:00:00Z", "ids": ["1", "q-plans"],
    })
    assert resp.json()["answered"] == ["q-plans", "1"]
    # The plan file is the chief's: recording marks never touched it.
    assert plan_file.read_text(encoding="utf-8") == plan_text

    # The chief rewrites the plan for something else: the id's mark stays. The
    # id-less one goes, since its position may now name another question.
    _write_plan(plan_file, "2026-10-10T09:05:00Z")
    for client in (client_a, client_b):
        assert client.get("/api/board/chief-plan").json()["answered"] == ["q-plans"]
    # A page still on the old plan records nothing.
    resp = client_a.post("/api/board/chief/answered", json={
        "updated_at": "2026-10-10T09:00:00Z", "ids": ["1"],
    })
    assert resp.json() == {
        "recorded": False, "updated_at": "2026-10-10T09:05:00Z", "answered": ["q-plans"],
    }


def test_no_plan_records_nothing(webapp_client, _bypass_gate):
    client, _, _ = webapp_client
    resp = client.post("/api/board/chief/answered", json={"updated_at": "", "ids": ["0"]})
    assert resp.json() == {"recorded": False, "updated_at": "", "answered": []}
    assert not chief_answers.CHIEF_ANSWERED_FILE.exists()


@pytest.mark.parametrize("body", [
    {"ids": ["0"]},
    {"updated_at": 5, "ids": ["0"]},
    {"updated_at": "x", "ids": "0"},
    {"updated_at": "x", "ids": [0]},
])
def test_malformed_body_is_refused(webapp_client, _bypass_gate, body):
    client, _, _ = webapp_client
    assert client.post("/api/board/chief/answered", json=body).status_code == 400


def _plan(*waiting: dict, updated_at: str = "v1", state: str = "ok") -> dict:
    return {"state": state, "updated_at": updated_at, "waiting_on_roberto": list(waiting)}  # term-name-exempt: the plan format's own field name


_ASK = {"id": "q", "question": "Ship it?", "asked_at": "2026-10-10"}


def test_unreadable_or_foreign_marks_read_as_none(tmp_path: Path):
    path = tmp_path / "answered.json"
    assert chief_answers.read_answered(_plan(_ASK), path) == []
    for junk in ("not json", '{"updated_at": "v1", "ids": ["q"]}', '{"marks": ["q"]}'):
        path.write_text(junk, encoding="utf-8")
        assert chief_answers.read_answered(_plan(_ASK), path) == []


@pytest.mark.parametrize("asked_again", [
    _plan(),
    _plan({**_ASK, "question": "Ship it on Friday?"}),
    _plan({**_ASK, "asked_at": "2026-10-11"}),
], ids=["removed", "reworded", "asked another day"])
def test_a_mark_ends_when_its_question_stops_waiting(tmp_path: Path, asked_again):
    path = tmp_path / "answered.json"
    chief_answers.record_answered(_plan(_ASK), ["q"], path)
    # A plan that could not be read says nothing about what still waits.
    assert chief_answers.read_answered({"state": "unreadable"}, path) == ["q"]
    assert chief_answers.read_answered(asked_again, path) == []
    # The same id asked again is a new ask.
    assert chief_answers.read_answered(_plan(_ASK), path) == []


_HEAD = (
    "Answers from the Board (2 of 3):\n"
    "1. [app-launcher#1] Approve the plans? \u2192 Yes {id: q-plans}\n"
    "   Attached: a.png\n"
    "2. Remember the last tab? \u2192 Other: yes\n"
    "Skipped: 3"
)


def _send(client, key: str, head: str = _HEAD, ids=("q-plans", "1"), also: str = ""):
    return client.post("/api/board/answers", json={"owner": [], "chief": {
        "key": key, "head": head, "owner_heading": "", "owner_lines": [], "also": also,
        "plan_updated_at": "2026-10-10T09:00:00Z", "answered_ids": list(ids),
    }})


@pytest.fixture
def _sends(webapp_client, _bypass_gate, monkeypatch):
    """A client over a plan with two questions, whose sends are stored but not run."""
    from app.webapp.routers.board import board_owner

    client, app, _ = webapp_client
    plan_file = Path(app.state.webapp_config.chief_plan_file)
    _write_plan(plan_file, "2026-10-10T09:00:00Z")
    monkeypatch.setattr(board_owner, "_run_in_background", lambda app, keys: None)
    return client, plan_file


def test_a_second_answer_is_never_sent(_sends):
    client, plan_file = _sends
    head = "Answers from the Board (1 of 2):\n1. Approve the plans? \u2192 Yes {id: q-plans}\nSkipped: 2"
    first = _send(client, "first-send", head, ["q-plans"]).json()
    assert first["already"] == []
    # Answered as soon as it is received, before the chief is told.
    assert client.get("/api/board/chief-plan").json()["answered"] == ["q-plans"]
    _write_plan(plan_file, "2026-10-10T09:05:00Z")

    second = _send(client, "second-send", head, ["q-plans"]).json()

    assert second == {"jobs": [], "already": [
        {"key": "q-plans", "reason": "answered", "answer": head.split("\n")[1]},
    ]}
    assert answer_jobs.get("second-send") is None


def test_only_the_unanswered_part_of_a_message_is_sent(_sends):
    client, _ = _sends
    head = "Answers from the Board (1 of 1):\n1. Approve the plans? \u2192 Yes {id: q-plans}"
    _send(client, "first-send", head, ["q-plans"])

    resp = _send(client, "second-send").json()

    assert [a["key"] for a in resp["already"]] == ["q-plans"]
    assert answer_jobs.get("second-send")["payload"]["head"] == (
        "Answers from the Board (1 of 2):\n2. Remember the last tab? \u2192 Other: yes\nSkipped: 3"
    )


def test_an_answer_to_a_question_no_longer_waiting_is_not_sent(_sends):
    client, _ = _sends
    head = "Answers from the Board (1 of 1):\n1. An older question? \u2192 Yes {id: q-plans}"

    resp = _send(client, "stale-send", head, ["q-plans"], also="and this").json()

    assert resp["already"] == [{"key": "q-plans", "reason": "gone", "answer": ""}]
    payload = answer_jobs.get("stale-send")["payload"]
    assert payload["head"] == ""
    # The worker's second pass marks nothing for the line that was cut.
    plan_file = Path(client.app.state.webapp_config.chief_plan_file)
    chief_answers.claim(
        chief_answers.read_plan_with_answers(plan_file), payload["head"],
        payload["answered_ids"], "stale-send", refuse_gone=False,
    )
    assert client.get("/api/board/chief-plan").json()["answered"] == []


def test_a_send_that_fails_gives_its_questions_back(_sends):
    from app.webapp.routers.board import board_owner

    client, _ = _sends
    _send(client, "failed-send")
    assert client.get("/api/board/chief-plan").json()["answered"] == ["q-plans", "1"]

    asyncio.run(board_owner._finish("failed-send", answer_jobs.FAILED, reason="no chief"))

    assert client.get("/api/board/chief-plan").json()["answered"] == []


def test_clean_ids_drops_blanks_and_duplicates_and_caps():
    assert chief_answers.clean_ids([" a ", "", "a", "b"]) == ["a", "b"]
    assert chief_answers.clean_ids(["x" * 500])[0] == "x" * chief_answers.MAX_ID_LEN
    many = [str(i) for i in range(chief_answers.MAX_IDS + 10)]
    assert len(chief_answers.clean_ids(many)) == chief_answers.MAX_IDS
    assert chief_answers.clean_ids(None) is None
    assert chief_answers.clean_ids(["a", 1]) is None

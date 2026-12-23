"""src/chief/planning/plan_dismiss.py and POST /api/board/chief/questions/{id}/dismiss (#3268).

fleet-config's ``chief_ops.py plan dismiss`` is replaced by a stand-in that
prints what the real verb prints, so no test reaches a real plan file or a
real fleet-config.
"""

from __future__ import annotations

import subprocess

import pytest

from src.chief.planning import plan_dismiss
from tests._pc_trust import treat_testclient_as_pc

_STAMP = "2026-12-20T10:00:00Z"
_PATH = "/api/board/chief/questions/{}/dismiss"


@pytest.fixture
def verb(monkeypatch):
    """Answer ``plan dismiss`` with ``verb["reply"]`` (exit code, stdout, stderr); records each argv."""
    state: dict = {"reply": (0, f"DISMISSED=q7 updated_at={_STAMP}\n", ""), "calls": []}

    def fake(fleet_config_dir, args, stdin="", timeout=0.0):
        state["calls"].append(args)
        reply = state["reply"]
        if isinstance(reply, Exception):
            raise reply
        return reply

    monkeypatch.setattr(plan_dismiss, "run_chief_ops", fake)
    return state


@pytest.fixture
def client(webapp_client, monkeypatch, tmp_path):
    treat_testclient_as_pc(monkeypatch)
    test_client, app, _ = webapp_client
    app.state.webapp_config.chief_plan_file = str(tmp_path / "chief-plan.json")
    return test_client


def test_route_is_passkey_gated(webapp_client):
    from src.middleware import _terminal_guard_level
    assert _terminal_guard_level(_PATH.format("q7")) == "passkey"
    test_client, _, _ = webapp_client
    assert test_client.post(_PATH.format("q7"), json={"updated_at": _STAMP}).status_code == 403


def test_dismissed_runs_the_verb_with_the_stamp_and_sends_no_chief_message(client, verb, tmp_path):
    resp = client.post(_PATH.format("q7"), json={"updated_at": _STAMP})
    assert resp.status_code == 200
    assert resp.json() == {"dismissed": True, "updated_at": _STAMP}
    plan_file = str(tmp_path / "chief-plan.json")
    assert verb["calls"] == [["plan", "--plan-file", plan_file, "dismiss", "q7", "--updated-at", _STAMP]]


@pytest.mark.parametrize(
    ("reply", "status", "body"),
    [
        pytest.param((0, "DISMISS=none id=q7\n", ""), 200, {"dismissed": False, "reason": "none"}, id="gone"),
        pytest.param((1, "DISMISS=stale id=q7 updated_at=2026-12-20T10:05:00Z\n", ""), 409, None, id="stale"),
        pytest.param((2, "", "invalid choice: 'dismiss'"), 503, None, id="old-fleet-config"),
        pytest.param(FileNotFoundError("no venv"), 503, None, id="no-fleet-config"),
        pytest.param(subprocess.TimeoutExpired("chief_ops", 30), 503, None, id="timeout"),
    ],
)
def test_each_writer_outcome_has_its_own_answer(client, verb, reply, status, body):
    verb["reply"] = reply
    resp = client.post(_PATH.format("q7"), json={"updated_at": _STAMP})
    assert resp.status_code == status, resp.text
    if body is not None:
        assert resp.json() == body
    if status == 409:
        assert "changed its questions" in resp.json()["detail"]


@pytest.mark.parametrize(
    ("qid", "payload"),
    [
        pytest.param("--plan-file", {"updated_at": _STAMP}, id="flag-shaped-id"),
        pytest.param("q7", {}, id="no-stamp"),
        pytest.param("q7", {"updated_at": "--x"}, id="flag-shaped-stamp"),
    ],
)
def test_bad_input_is_400_before_any_process(client, verb, qid, payload):
    assert client.post(_PATH.format(qid), json=payload).status_code == 400
    assert verb["calls"] == []

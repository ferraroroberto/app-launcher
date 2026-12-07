"""The Board drawer's Pause, Continue and Restart: the store, the card block and the routes."""

from __future__ import annotations

import dataclasses
import json
from typing import Any, Dict, List

import pytest

from src.board import lane_steer
from src.clients.session import SessionHostError

SENT_AT = 1_000_000.0


def _card(**extra: Any) -> Dict[str, Any]:
    card = {"session_id": "s1", "kind": "pty", "agent": "claude", "label": "",
            "alive": True, "status": "working", "age_seconds": 5, "state_sid": "conv-1"}
    card.update(extra)
    return card


# ------------------------------------------------------------------ delivery


@pytest.mark.parametrize("verdict, delivery", [
    ({"submit_state": "confirmed"}, lane_steer.DELIVERED),
    ({"submit_state": "pending"}, lane_steer.PENDING),
    ({"submit_state": "unconfirmed"}, lane_steer.UNCONFIRMED),
    ({"submit_state": "not_submitted"}, lane_steer.FAILED),
    ({"delivered": True}, lane_steer.DELIVERED),
    ({}, lane_steer.UNCONFIRMED),
])
def test_delivery_keeps_each_verdict_apart(verdict, delivery):
    assert lane_steer.delivery_of(verdict) == delivery


# ---------------------------------------------------------------- the store


def test_a_pause_is_remembered_and_cleared(tmp_path):
    path = tmp_path / "pauses.json"
    lane_steer.record_pause("s1", lane_steer.DELIVERED, path=path)
    assert lane_steer.read_pauses(path)["s1"]["delivery"] == lane_steer.DELIVERED
    assert lane_steer.clear_pause("s1", path=path) is True
    assert lane_steer.read_pauses(path) == {}
    assert lane_steer.clear_pause("s1", path=path) is False


def test_a_corrupt_or_stale_store_reads_as_no_pauses(tmp_path):
    path = tmp_path / "pauses.json"
    path.write_text("{not json", encoding="utf-8")
    assert lane_steer.read_pauses(path) == {}
    path.write_text(json.dumps({
        "old": {"sent_at": SENT_AT, "delivery": "delivered"},
        "odd": {"sent_at": SENT_AT, "delivery": "sideways"},
    }), encoding="utf-8")
    assert lane_steer.read_pauses(path, now=SENT_AT + lane_steer.MAX_AGE_S + 1) == {}
    assert lane_steer.read_pauses(path, now=SENT_AT) == {
        "old": {"sent_at": SENT_AT, "delivery": "delivered", "reason": ""},
    }


# ------------------------------------------------------------- pause state


def test_paused_only_once_the_turn_ended_after_the_send():
    record = {"sent_at": SENT_AT, "delivery": lane_steer.DELIVERED}
    # Still working: the pause is sent, not taken.
    assert lane_steer.pause_state(record, "working", 0, SENT_AT + 30) == "sent"
    # Idle since before the send: the steer has not started its turn yet.
    assert lane_steer.pause_state(record, "idle", 60, SENT_AT + 30) == "sent"
    # Idle since after the send: the lane stopped.
    assert lane_steer.pause_state(record, "idle", 10, SENT_AT + 30) == "paused"
    # No anchor: unknown, so not paused.
    assert lane_steer.pause_state(record, "idle", None, SENT_AT + 30) == "sent"


@pytest.mark.parametrize("delivery", [lane_steer.FAILED, lane_steer.UNCONFIRMED])
def test_an_unconfirmed_or_failed_send_keeps_its_own_state(delivery):
    record = {"sent_at": SENT_AT, "delivery": delivery}
    assert lane_steer.pause_state(record, "idle", 1, SENT_AT + 30) == delivery


# --------------------------------------------------------------- annotate


def test_annotate_offers_restart_on_a_lane_only():
    cards = [_card(), _card(session_id="s2")]
    lane_steer.annotate(cards, {"s1"}, {}, now=SENT_AT)
    assert cards[0]["steer"] == {"lane": True, "disabled": None, "restart": None, "pause": None}
    assert cards[1]["steer"]["lane"] is False
    assert cards[1]["steer"]["restart"] == "Only a chief lane can be restarted"


def test_annotate_gives_the_chief_and_a_channel_no_steer():
    cards = [_card(label="chief"), _card(session_id="s2", label="telegram:home"),
             _card(session_id="s3", alive=False)]
    lane_steer.annotate(cards, {"s1", "s2", "s3"}, {}, now=SENT_AT)
    assert [c["steer"] for c in cards] == [None, None, None]


def test_annotate_disables_a_detached_session_with_the_reason():
    cards = [_card(kind="remote")]
    lane_steer.annotate(cards, {"s1"}, {}, now=SENT_AT)
    reason = "Detached session: steer it from its own console on the PC"
    assert cards[0]["steer"]["disabled"] == reason
    assert cards[0]["steer"]["restart"] == reason


def test_annotate_reads_a_remembered_pause_against_the_card():
    record = {"sent_at": SENT_AT, "delivery": lane_steer.UNCONFIRMED, "reason": "unverified"}
    cards = [_card(status="idle", age_seconds=1)]
    lane_steer.annotate(cards, set(), {"s1": record}, now=SENT_AT + 30)
    assert cards[0]["steer"]["pause"] == {
        "state": "unconfirmed", "sent_at": SENT_AT, "reason": "unverified"}


def test_an_unreadable_lane_list_makes_lane_unknown():
    cards = [_card()]
    lane_steer.annotate(cards, None, {}, now=SENT_AT)
    assert cards[0]["steer"]["lane"] is None
    assert "can't be read" in cards[0]["steer"]["restart"]


# ------------------------------------------------------------------ routes


@pytest.fixture
def lane_client(webapp_client, monkeypatch, tmp_path):
    """The webapp with one live Claude PTY ``s1``, a chief lane in the registry."""
    from src import middleware

    monkeypatch.setattr(middleware.trust, "LOOPBACK_HOSTS",
                        frozenset({"testclient", "127.0.0.1", "::1", "localhost"}))
    client, app, overrides = webapp_client
    managed = tmp_path / "chief-managed.json"
    managed.write_text(json.dumps({"s1": {"repo": "repo-a", "number": 7}}), encoding="utf-8")
    app.state.webapp_config = dataclasses.replace(
        app.state.webapp_config, chief_managed_file=str(managed))
    session = overrides["session"]
    live = {"session_id": "s1", "kind": "pty", "agent": "claude", "alive": True,
            "project_dir": "<root>/repo-a", "name": "repo-a", "label": "",
            "manual_title": "repo-a#7 Fix it"}
    session.list_sessions.return_value = [live]
    return client, session, app.state.webapp_config


def _steer(client, action):
    return client.post("/api/board/sessions/s1/steer", json={"action": action})


def test_pause_sends_the_server_text_and_is_remembered(lane_client):
    client, session, _cfg = lane_client
    session.send_input.return_value = {"submit_state": "confirmed", "reason": "ok"}
    resp = _steer(client, "pause")
    assert resp.status_code == 200 and resp.json()["delivery"] == "delivered"
    port_sid_text = session.send_input.call_args.args[1:4]
    assert port_sid_text == ("s1", lane_steer.STEER_TEXT["pause"], True)
    assert lane_steer.read_pauses()["s1"]["delivery"] == "delivered"


def test_a_failed_pause_is_recorded_and_sent_once(lane_client):
    client, session, _cfg = lane_client
    session.send_input.side_effect = SessionHostError("session exited", status=409)
    resp = _steer(client, "pause")
    assert resp.status_code == 200
    assert resp.json()["delivery"] == "failed"
    assert session.send_input.call_count == 1
    assert lane_steer.read_pauses()["s1"]["reason"] == "session exited"


def test_continue_clears_the_pause_unless_it_failed(lane_client):
    client, session, _cfg = lane_client
    lane_steer.record_pause("s1", lane_steer.DELIVERED)
    session.send_input.return_value = {"submit_state": "not_submitted"}
    assert _steer(client, "continue").json()["delivery"] == "failed"
    assert "s1" in lane_steer.read_pauses()
    session.send_input.return_value = {"submit_state": "pending", "reason": "deferred"}
    assert _steer(client, "continue").json()["delivery"] == "pending"
    assert lane_steer.read_pauses() == {}


def test_steer_refuses_the_chief_and_an_unknown_action(lane_client):
    client, session, _cfg = lane_client
    assert _steer(client, "explode").status_code == 400
    session.list_sessions.return_value = [{**session.list_sessions.return_value[0], "label": "chief"}]
    assert _steer(client, "pause").status_code == 409
    session.send_input.assert_not_called()


@pytest.fixture
def restart_env(lane_client, monkeypatch):
    """Restart with the conversation id known, the spawn and the fleet helpers recorded."""
    from app.webapp.routers import board_lane

    client, session, cfg = lane_client
    monkeypatch.setattr(board_lane.board, "state_sid_for_session", lambda live, rows, sid: "conv-1")
    monkeypatch.setattr(board_lane, "STOP_POLL_S", 0)
    session.get_session.return_value = {"alive": False}
    spawned: List[Dict[str, Any]] = []

    async def fake_spawn(_fn, _cfg, **kw):
        spawned.append(kw)
        return {"session_id": "s2"}, "s2"

    monkeypatch.setattr(board_lane, "spawn_launcher_session", fake_spawn)
    carried: List[Any] = []

    async def fake_carry(_cfg, old, new, mark, project_dir):
        carried.append((old, new, mark))

    monkeypatch.setattr(board_lane, "_carry_lane_marks", fake_carry)
    return client, session, spawned, carried


def test_restart_resumes_the_same_conversation_in_the_same_folder(restart_env):
    client, session, spawned, carried = restart_env
    lane_steer.record_pause("s1", lane_steer.DELIVERED)
    resp = client.post("/api/board/sessions/s1/restart", json={})
    assert resp.status_code == 200, resp.text
    assert resp.json()["stopped"] is True
    assert session.stop.call_args.args[1:] == ("s1", "quit")
    flags = spawned[0]["flags"]
    assert "--resume conv-1" in flags and "--model" not in flags
    assert flags.endswith(f'"{lane_steer.RESTART_TEXT}"')
    assert str(spawned[0]["project_dir"]).replace("\\", "/") == "<root>/repo-a"
    session.rename.assert_called_once()
    assert session.rename.call_args.args[1:] == ("s2", "repo-a#7 Fix it")
    assert carried == [("s1", "s2", {"repo": "repo-a", "number": 7})]
    assert lane_steer.read_pauses() == {}


def test_restart_resumes_a_session_that_is_not_a_lane_without_lane_marks(restart_env):
    client, session, spawned, carried = restart_env
    session.list_sessions.return_value = [
        {**session.list_sessions.return_value[0], "session_id": "s9", "manual_title": ""}]
    resp = client.post("/api/board/sessions/s9/restart", json={})
    assert resp.status_code == 200, resp.text
    assert session.stop.call_args.args[1:] == ("s9", "quit")
    assert "--resume conv-1" in spawned[0]["flags"]
    session.rename.assert_not_called()
    assert carried == []


@pytest.mark.parametrize("extra, detail", [
    ({"agent": "copilot"}, "Restart resumes Claude conversations only"),
    ({"kind": "remote"}, "Detached session: steer it from its own console on the PC"),
    ({"label": "chief"}, "The chief is steered from its own chat"),
])
def test_restart_refuses_a_session_it_cannot_resume_and_stops_nothing(restart_env, extra, detail):
    client, session, spawned, _carried = restart_env
    session.list_sessions.return_value = [{**session.list_sessions.return_value[0], **extra}]
    resp = client.post("/api/board/sessions/s1/restart", json={})
    assert resp.status_code == 409
    assert resp.json()["detail"] == detail
    session.stop.assert_not_called()
    assert spawned == []


def test_restart_refuses_a_session_whose_conversation_is_unknown(restart_env, monkeypatch):
    from app.webapp.routers import board_lane

    client, session, spawned, _carried = restart_env
    monkeypatch.setattr(board_lane.board, "state_sid_for_session", lambda live, rows, sid: None)
    resp = client.post("/api/board/sessions/s1/restart", json={})
    assert resp.status_code == 409
    assert resp.json()["detail"] == "This session's conversation id is not known yet"
    session.stop.assert_not_called()
    assert spawned == []


def test_the_drawer_restart_stays_on_a_lane_while_the_menu_takes_any_session():
    card = _card(session_id="s2")
    assert lane_steer.session_restart_refusal(card) is None
    assert lane_steer.restart_refusal(card, {"s1"}) == "Only a chief lane can be restarted"
    assert lane_steer.restart_refusal(card, {"s2"}) is None


def test_a_failed_start_says_the_old_session_was_stopped(restart_env, monkeypatch):
    from app.webapp.routers import board_lane

    client, session, _spawned, _carried = restart_env

    async def broken_spawn(_fn, _cfg, **kw):
        raise RuntimeError("no claude on PATH")

    monkeypatch.setattr(board_lane, "spawn_launcher_session", broken_spawn)
    resp = client.post("/api/board/sessions/s1/restart", json={})
    assert resp.status_code == 502
    assert resp.json()["detail"].startswith("The old session was stopped, but the new one failed")


def test_a_lane_that_will_not_stop_starts_nothing(restart_env, monkeypatch):
    from app.webapp.routers import board_lane

    client, session, spawned, _carried = restart_env
    monkeypatch.setattr(board_lane, "STOP_WAIT_S", 0)
    monkeypatch.setattr(board_lane, "KILL_WAIT_S", 0)
    session.get_session.return_value = {"alive": True}
    resp = client.post("/api/board/sessions/s1/restart", json={})
    assert resp.status_code == 502
    assert resp.json()["detail"] == "The session did not stop, so no new session was started"
    assert [c.args[2] for c in session.stop.call_args_list] == ["quit", "kill"]
    assert spawned == []


# ------------------------------------------------- evidence for an unconfirmed send


def _user_line(text, stamp: float, blocks: bool = False) -> str:
    from datetime import datetime, timezone
    iso = datetime.fromtimestamp(stamp, timezone.utc).isoformat().replace("+00:00", "Z")
    content = [{"type": "text", "text": text}] if blocks else text
    return json.dumps({"type": "user", "timestamp": iso, "message": {"role": "user", "content": content}})


@pytest.mark.parametrize("blocks", [False, True])
def test_a_pause_in_the_transcript_after_the_send_is_taken(tmp_path, blocks):
    path = tmp_path / "convo.jsonl"
    path.write_text(_user_line(lane_steer.STEER_TEXT["pause"], SENT_AT + 2, blocks) + "\n", encoding="utf-8")
    assert lane_steer.steer_taken(path, lane_steer.STEER_TEXT["pause"], SENT_AT) is True


def _last_prompt(text) -> str:
    return json.dumps({"type": "last-prompt", "lastPrompt": text, "sessionId": "conv-1"})


def test_the_newest_last_prompt_decides_when_the_user_line_is_out_of_the_tail(tmp_path):
    path = tmp_path / "convo.jsonl"
    pause = lane_steer.STEER_TEXT["pause"]
    path.write_text(_last_prompt(pause) + "\n", encoding="utf-8")
    assert lane_steer.steer_taken(path, pause, SENT_AT) is True
    # A later prompt (a Continue) is the lane's last one: the Pause is not what it holds now.
    path.write_text(_last_prompt(pause) + "\n" + _last_prompt(lane_steer.STEER_TEXT["continue"]) + "\n",
                    encoding="utf-8")
    assert lane_steer.steer_taken(path, pause, SENT_AT) is False


def test_an_older_pause_or_no_transcript_is_no_evidence(tmp_path):
    path = tmp_path / "convo.jsonl"
    path.write_text(_user_line(lane_steer.STEER_TEXT["pause"], SENT_AT - 600) + "\n", encoding="utf-8")
    assert lane_steer.steer_taken(path, lane_steer.STEER_TEXT["pause"], SENT_AT) is False
    assert lane_steer.steer_taken(tmp_path / "missing.jsonl", lane_steer.STEER_TEXT["pause"], SENT_AT) is False
    assert lane_steer.steer_taken(None, lane_steer.STEER_TEXT["pause"], SENT_AT) is False


def test_a_taken_unconfirmed_pause_reads_sent_then_paused(tmp_path):
    path = tmp_path / "convo.jsonl"
    path.write_text(_user_line(lane_steer.STEER_TEXT["pause"], SENT_AT + 1) + "\n", encoding="utf-8")
    records = {"s1": {"sent_at": SENT_AT, "delivery": lane_steer.UNCONFIRMED, "reason": "unverified"}}
    rows = {"conv-1": {"transcript_path": str(path)}}
    cards = [_card(status="idle", age_seconds=10)]
    taken = lane_steer.taken_pauses(cards, rows, records)
    assert taken == {"s1"}
    lane_steer.annotate(cards, set(), records, taken=taken, now=SENT_AT + 30)
    assert cards[0]["steer"]["pause"]["state"] == "paused"
    working = [_card(status="working", age_seconds=1)]
    lane_steer.annotate(working, set(), records, taken=taken, now=SENT_AT + 30)
    assert working[0]["steer"]["pause"]["state"] == "sent"
    # Without the evidence the same record stays unconfirmed.
    untaken = [_card(status="idle", age_seconds=10)]
    lane_steer.annotate(untaken, set(), records, now=SENT_AT + 30)
    assert untaken[0]["steer"]["pause"]["state"] == "unconfirmed"


def _remember_dead(client, project_dir, **extra):
    from src.supervisor import sessions as session_parts

    watch = session_parts.SessionWatch()
    watch.gone["s7"] = session_parts.Seen(
        session_id="s7", conversation="conv-7", name="repo-b", title="Fix it too",
        project_dir=str(project_dir), **extra)
    client.app.state.session_watch = watch
    return watch


def test_restart_resumes_a_flagged_session_the_host_already_dropped(restart_env, tmp_path):
    client, session, spawned, _carried = restart_env
    watch = _remember_dead(client, tmp_path)
    resp = client.post("/api/board/sessions/s7/restart", json={})
    assert resp.status_code == 200, resp.text
    session.stop.assert_not_called()
    assert "--resume conv-7" in spawned[0]["flags"]
    assert spawned[0]["project_dir"] == tmp_path and spawned[0]["name"] == "repo-b"
    assert session.rename.call_args.args[1:] == ("s2", "Fix it too")
    assert watch.gone_session("s7") is None


def test_restart_of_a_remembered_session_whose_folder_is_gone_starts_nothing(restart_env, tmp_path):
    client, session, spawned, _carried = restart_env
    watch = _remember_dead(client, tmp_path / "missing")
    resp = client.post("/api/board/sessions/s7/restart", json={})
    assert resp.status_code == 409 and "folder" in resp.json()["detail"]
    assert spawned == [] and watch.gone_session("s7") is not None


def test_restart_of_a_session_nobody_remembers_is_still_not_running(restart_env):
    client, _session, spawned, _carried = restart_env
    resp = client.post("/api/board/sessions/s7/restart", json={})
    assert resp.status_code == 404 and spawned == []

"""Life OS API: each conversation's live state, its pin, and Resume on an open one."""

from __future__ import annotations

import json

import pytest

from src.board.cards import card_status
from src.life_os import session_capture
from src.life_os.live_state import LiveState, state_of
from src.webapp_config import load_webapp_config
from tests._pc_trust import treat_testclient_as_pc
from tests.api.life_os._life_os_support import RESUMABLE_SID

LIST = "/api/skill-repo/skills/journal-daily/conversations"
FERRY = "2026-08-01-0900-ferry-booking.md"


@pytest.fixture
def life(life_os_client, tmp_path, monkeypatch):
    """The client, plus the session list and hook state the host would report."""
    from src.clients import session as session_client

    treat_testclient_as_pc(monkeypatch)
    client, app, overrides = life_os_client
    sessions: list = []
    calls: list = []

    def list_sessions(port):
        calls.append(port)
        if sessions == ["down"]:
            raise session_client.SessionHostError("down")
        return list(sessions)

    monkeypatch.setattr(session_client, "list_sessions", list_sessions)
    state = tmp_path / "sessions_state.json"
    app.state.webapp_config.sessions_state_file = str(state)
    return client, app, overrides, sessions, calls, state


def _live(client) -> dict:
    return {r["file"]: r["live"] for r in client.get(LIST).json()["conversations"]}


def test_every_card_status_maps_to_a_mark():
    marks = {status: state_of([status]) for status in card_status.CARD_STATUSES}
    assert {s for s, m in marks.items() if m is LiveState.RUNNING} == {
        card_status.WORKING, card_status.WAITING_ON_TASK, card_status.TOOL_PENDING}
    assert {s for s, m in marks.items() if m is LiveState.UNKNOWN} == {card_status.UNKNOWN}
    assert LiveState.NONE not in marks.values()
    assert state_of([]) is LiveState.NONE
    assert state_of([None]) is LiveState.UNKNOWN
    assert state_of([card_status.IDLE, card_status.WORKING]) is LiveState.RUNNING


def test_an_unreachable_host_is_unknown_never_none(life):
    client, _, _, sessions, _, _ = life
    sessions.append("down")
    assert set(_live(client).values()) == {"unknown"}


def test_the_list_marks_the_attached_conversation_in_one_host_read(life):
    client, _, _, sessions, calls, state = life
    assert set(_live(client).values()) == {"none"}
    sessions.append({"session_id": "s-live", "alive": True, "agent": "claude", "kind": "pty",
                     "flags": f"--resume {RESUMABLE_SID}"})
    from datetime import datetime, timezone
    for stamp, expected in (("working", "running"), ("idle", "waiting")):
        state.write_text(json.dumps({RESUMABLE_SID: {
            "status": stamp, "agent": "claude", "launcher_session_id": "s-live",
            "updated_at": datetime.now(timezone.utc).isoformat()}}), encoding="utf-8")
        calls.clear()
        live = _live(client)
        assert live.pop(FERRY) == expected
        assert set(live.values()) == {"none"}
        assert len(calls) == 1


def test_a_pin_is_idempotent_persists_and_marks_its_row(life):
    client, app, overrides, _, _, _ = life
    life_os_dir = app.state.webapp_config.life_os_dir

    def pinned() -> list:
        # A pin reloads the config from disk, which this fixture's folder is not in.
        app.state.webapp_config.life_os_dir = life_os_dir
        return [r["file"] for r in client.get(LIST).json()["conversations"] if r["pinned"]]

    assert pinned() == []
    for _ in range(2):
        assert client.post(LIST + "/pin", json={"file": FERRY, "pinned": True}).status_code == 200
    stored = load_webapp_config(overrides["tmp_webapp_cfg_path"]).life_os_conversation_pins
    assert stored == [f"journal-daily/{FERRY}"]
    assert pinned() == [FERRY]
    assert client.post(LIST + "/pin", json={"file": FERRY, "pinned": False}).status_code == 200
    assert pinned() == []


@pytest.mark.parametrize("body", [
    {}, {"file": FERRY}, {"file": FERRY, "pinned": "yes"}, {"file": "../x.md", "pinned": True},
    {"file": "a\\b.md", "pinned": True}, {"file": "index.json", "pinned": True}])
def test_a_pin_refuses_what_is_not_a_capture_name(life, body):
    client, app, *_ = life
    assert client.post(LIST + "/pin", json=body).status_code == 400
    assert app.state.webapp_config.life_os_conversation_pins == []


def test_resume_opens_a_running_conversation_and_else_honours_the_pick(life, monkeypatch):
    from app.webapp.routers.life_os import life_os_spawn

    client, _, _, sessions, _, _ = life
    spawned: list = []
    monkeypatch.setattr(life_os_spawn, "spawn_claude_session",
                        lambda *a, **k: spawned.append((a, k)) or {"session_id": "new"})
    row = next(r for r in client.get(LIST).json()["conversations"] if r["file"] == FERRY)
    body = {"action": "resume", "mode": "remote", "model": "claude:haiku", "open_if_running": True,
            "capture": {k: row[k] for k in ("path", "revision", "agent", "sid")}}
    sessions.append({"session_id": "s-live", "alive": True, "flags": f"--resume {RESUMABLE_SID}"})
    reply = client.post(LIST + "/launch", json=body).json()
    assert reply["conversation_action"] == "open" and reply["session"]["session_id"] == "s-live"
    assert spawned == []
    sessions.clear()
    reply = client.post(LIST + "/launch", json=body)
    assert reply.status_code == 200, reply.text
    assert reply.json()["conversation_action"] == "resume"
    assert len(spawned) == 1 and "haiku" in str(spawned[0])


def test_a_live_row_names_the_saved_conversation_the_list_pins(life):
    """Live now's Pin: the capture the session is on, by the id the list keys
    its pin on; ``null`` until one is saved, and unreadable is said apart."""
    client, app, _, sessions, _, state = life

    def _row() -> dict:
        return client.get("/api/skill-repo/live").json()["sessions"][0]

    sessions.append({
        "session_id": "s-live", "alive": True, "agent": "claude", "kind": "pty",
        "name": "journal-daily", "project_dir": app.state.webapp_config.life_os_dir,
        "flags": "--resume 00000000-0000-4000-8000-000000000000"})
    state.write_text("{}", encoding="utf-8")
    assert (_row()["pin"], _row()["pin_unknown"]) == (None, False)

    sessions[0]["flags"] = f"--resume {RESUMABLE_SID}"
    pin = {"skill": "journal-daily", "file": FERRY, "pinned": False}
    assert _row()["pin"] == pin
    app.state.webapp_config.life_os_conversation_pins = [f"journal-daily/{FERRY}"]
    assert _row()["pin"] == {**pin, "pinned": True}

    app.state.webapp_config.fleet_config_dir += "-gone"
    session_capture._found.clear()
    assert (_row()["pin"], _row()["pin_unknown"]) == (None, True)

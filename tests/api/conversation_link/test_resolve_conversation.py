"""The ``#resume/<id>`` deep link's routes: resolving a conversation id to its
project and live session, and a resume launch that never starts a second
session on a conversation already open."""

from __future__ import annotations

import json
import os
import time
from pathlib import Path

import pytest

from src.session_view.files.directory_names import normalize_dir
from src.session_view.reading import transcript_locate
from tests._pc_trust import treat_testclient_as_pc

CONVERSATION = "11111111-2222-3333-4444-555555555555"
OTHER = "99999999-2222-3333-4444-555555555555"


def _write_transcript(folder: Path, cid: str, cwd: Path) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{cid}.jsonl"
    path.write_text(json.dumps({
        "type": "user", "cwd": str(cwd), "sessionId": cid, "entrypoint": "cli",
        "message": {"role": "user", "content": "Fix the login bug"},
    }) + "\n", encoding="utf-8")
    return path


@pytest.fixture
def setup(webapp_client, monkeypatch, tmp_path):
    client, _, overrides = webapp_client
    treat_testclient_as_pc(monkeypatch)
    project = overrides["tmp_projects_dir"] / "live-proj"
    project.mkdir()
    claude_projects = tmp_path / "claude-projects"
    claude_projects.mkdir()
    monkeypatch.setattr(transcript_locate, "_CLAUDE_PROJECTS_DIR", claude_projects)
    monkeypatch.setattr(transcript_locate, "_CLAUDE_SESSIONS_DIR", tmp_path / "claude-sessions")
    folder = claude_projects / transcript_locate._CLAUDE_SLUG_RE.sub("-", normalize_dir(project))
    past = _write_transcript(folder, CONVERSATION, project)
    # A past conversation: last written a day ago.
    os.utime(past, (time.time() - 86400, time.time() - 86400))

    spawned: list = []
    from app.webapp.routers.machine import apps as apps_router

    def fake_spawn(project_dir, name, flags, port, kind="pty", agent="claude",
                   rows=40, cols=120, history_lines=None):
        spawned.append(flags)
        return {"session_id": "new-sid", "kind": kind, "agent": agent}

    monkeypatch.setattr(apps_router, "spawn_claude_session", fake_spawn)
    return client, overrides["session"], project, spawned


def _live(project: Path, cid: str, sid: str = "live-sid") -> dict:
    return {
        "session_id": sid, "agent": "claude", "kind": "pty", "alive": True,
        "project_dir": str(project), "started_at": time.time() - 5,
        "flags": f"--resume {cid}",
    }


def test_a_past_conversation_resolves_to_its_project(setup):
    client, _, _, _ = setup
    resp = client.get(f"/api/claude-code/resolve-conversation/{CONVERSATION}")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["app_id"] == "live-proj" and body["live_sid"] is None
    assert body["resumable"] is True and body["busy"] is False
    assert set(body["timing_ms"]) == {"located", "total"}


def test_an_upper_case_id_and_a_project_hint_resolve_the_same(setup):
    client, _, _, _ = setup
    resp = client.get(f"/api/claude-code/resolve-conversation/{CONVERSATION.upper()}?project=live-proj")
    assert resp.status_code == 200 and resp.json()["app_id"] == "live-proj"


def test_a_live_session_on_it_is_named_and_not_resumable(setup):
    client, session, project, _ = setup
    session.list_sessions.return_value = [_live(project, CONVERSATION)]
    body = client.get(f"/api/claude-code/resolve-conversation/{CONVERSATION}").json()
    assert body["live_sid"] == "live-sid" and body["session"]["session_id"] == "live-sid"
    assert body["resumable"] is False


def test_a_live_session_on_another_conversation_is_not_it(setup):
    client, session, project, _ = setup
    folder = next(transcript_locate._CLAUDE_PROJECTS_DIR.iterdir())
    _write_transcript(folder, OTHER, project)
    session.list_sessions.return_value = [dict(_live(project, OTHER), flags="")]
    body = client.get(f"/api/claude-code/resolve-conversation/{CONVERSATION}").json()
    assert body["live_sid"] is None and body["resumable"] is True


def test_an_unknown_id_is_404_and_a_malformed_one_400(setup):
    client, _, _, _ = setup
    resp = client.get(f"/api/claude-code/resolve-conversation/{OTHER}")
    assert resp.status_code == 404 and OTHER in resp.json()["detail"]
    assert client.get("/api/claude-code/resolve-conversation/not-an-id").status_code == 400


def test_an_unreadable_session_list_is_503_not_a_launch(setup):
    client, session, _, _ = setup
    session.list_sessions.side_effect = session.SessionHostError("down")
    assert client.get(f"/api/claude-code/resolve-conversation/{CONVERSATION}").status_code == 503


def test_the_route_is_refused_off_the_tailnet(webapp_client):
    client, _, _ = webapp_client
    assert client.get(f"/api/claude-code/resolve-conversation/{CONVERSATION}").status_code == 403


def test_a_resume_launch_of_a_live_conversation_is_409(setup):
    client, session, project, spawned = setup
    session.list_sessions.return_value = [_live(project, CONVERSATION)]
    resp = client.post("/api/apps/live-proj/launch", json={"agent": "claude", "resume_id": CONVERSATION})
    assert resp.status_code == 409 and "already open" in resp.json()["detail"]
    assert spawned == []


def test_a_resume_launch_with_no_live_session_spawns_it(setup):
    client, _, _, spawned = setup
    resp = client.post("/api/apps/live-proj/launch", json={"agent": "claude", "resume_id": CONVERSATION})
    assert resp.status_code == 200, resp.text
    assert spawned and f"--resume {CONVERSATION}" in spawned[0]


def test_a_conversation_held_by_an_unpairable_process_is_busy(setup, monkeypatch):
    client, session, project, spawned = setup
    from src.session_view.conversation import conversation_link
    now = time.time()
    registry = [
        {"sessionId": CONVERSATION, "cwd": str(project), "startedAt": int(now * 1000), "pid": 1},
        {"sessionId": OTHER, "cwd": str(project), "startedAt": int(now * 1000), "pid": 2},
    ]
    monkeypatch.setattr(conversation_link, "running_registry", lambda: registry)
    # Two sessions launched together, neither naming its conversation.
    twins = [dict(_live(project, CONVERSATION, sid), flags="", started_at=now) for sid in ("a", "b")]
    session.list_sessions.return_value = twins
    body = client.get(f"/api/claude-code/resolve-conversation/{CONVERSATION}").json()
    assert body["live_sid"] is None and body["busy"] is True and body["resumable"] is False
    resp = client.post("/api/apps/live-proj/launch", json={"agent": "claude", "resume_id": CONVERSATION})
    assert resp.status_code == 409 and "already running" in resp.json()["detail"]
    assert spawned == []

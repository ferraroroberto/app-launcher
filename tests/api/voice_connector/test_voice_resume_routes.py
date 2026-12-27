"""The launcher routes the voice connector's write tools rely on: a project's
past conversations with no live session, a Coding launch pinned to one of
them by ``resume_id``, and a Life OS resume that answers an open conversation
with its session, and the voice origin on a sent message's audit line."""

from __future__ import annotations

import pytest

from src.session_view.screen import resume_picker
from tests._pc_trust import treat_testclient_as_pc

CONVERSATION = "11111111-2222-3333-4444-555555555555"
LISTED = [{"id": CONVERSATION, "title": "Fix the login bug", "updated_at": "2026-12-17T10:00:00+00:00"}]


@pytest.fixture
def _from_this_pc(monkeypatch):
    treat_testclient_as_pc(monkeypatch)


@pytest.fixture
def project(webapp_client, monkeypatch):
    client, _, overrides = webapp_client
    (overrides["tmp_projects_dir"] / "live-proj").mkdir()
    seen = []

    def listing(project_dir):
        seen.append(project_dir)
        return [dict(s) for s in LISTED]

    monkeypatch.setattr(resume_picker, "list_sessions", listing)
    # A launch checks its one conversation, against the same listing here.
    monkeypatch.setattr(resume_picker, "offered_session",
                        lambda project_dir, sid: resume_picker.pick_session(listing(project_dir), sid))
    return client, seen


@pytest.fixture
def spawn_args(monkeypatch):
    from app.webapp.routers.machine import apps as apps_router

    captured: dict = {}

    def fake_spawn(project_dir, name, flags, port, kind="pty", agent="claude",
                   rows=40, cols=120, history_lines=None):
        captured.update(flags=flags, agent=agent)
        return {"session_id": "s1", "kind": kind, "agent": agent}

    monkeypatch.setattr(apps_router, "spawn_claude_session", fake_spawn)
    return captured


def test_a_projects_past_conversations_need_no_live_session(project, _from_this_pc):
    client, seen = project
    resp = client.get("/api/claude-code/projects/live-proj/resume-sessions")
    assert resp.status_code == 200, resp.text
    assert resp.json() == {"available": True, "reason": None, "sessions": LISTED}
    assert seen and seen[0].replace("\\", "/").endswith("/live-proj")


def test_an_unknown_project_is_404(project, _from_this_pc):
    client, _ = project
    assert client.get("/api/claude-code/projects/nope/resume-sessions").status_code == 404


def test_the_route_is_refused_off_the_tailnet(project):
    client, _ = project
    assert client.get("/api/claude-code/projects/live-proj/resume-sessions").status_code == 403


def test_resume_id_launches_claude_on_that_conversation(project, spawn_args):
    client, _ = project
    resp = client.post("/api/apps/live-proj/launch", json={"agent": "claude", "resume_id": CONVERSATION})
    assert resp.status_code == 200, resp.text
    assert f"--resume {CONVERSATION}" in spawn_args["flags"]
    # A named conversation with no model asked for keeps its own model.
    assert "--model" not in spawn_args["flags"]


def test_a_resume_id_no_longer_listed_is_409(project, spawn_args):
    client, _ = project
    resp = client.post("/api/apps/live-proj/launch",
                       json={"agent": "claude", "resume_id": "99999999-2222-3333-4444-555555555555"})
    assert resp.status_code == 409 and "no longer offered" in resp.json()["detail"]
    assert spawn_args == {}


@pytest.mark.parametrize("body, status", [
    ({"agent": "claude", "resume_id": "not-an-id"}, 400),
    ({"agent": "codex", "resume_id": CONVERSATION}, 400),
])
def test_a_bad_resume_id_is_400(project, spawn_args, monkeypatch, body, status):
    from app.webapp.routers.machine import apps as apps_router
    monkeypatch.setattr(apps_router.agents, "is_installed", lambda _: True)
    client, _ = project
    assert client.post("/api/apps/live-proj/launch", json=body).status_code == status
    assert spawn_args == {}


def test_open_if_running_answers_with_the_open_session(webapp_client, monkeypatch, _from_this_pc):
    from app.webapp.routers.life_os import life_os_conversations as conv

    seen = {}

    async def fake_resume_or_open(skill, request, body, row, **_kwargs):
        seen.update(skill=skill.id, row=row)
        return {"conversation_action": "open", "session": {"session_id": "abc"}}

    monkeypatch.setattr(conv, "resume_or_open", fake_resume_or_open)
    monkeypatch.setattr(conv, "resolve_skill", lambda cfg, skill_id: type("S", (), {"id": skill_id})())
    client, _, _ = webapp_client
    capture = {"path": "sleep/c1.md", "revision": "r1", "agent": "claude", "sid": "aaaa", "extra": "x"}
    resp = client.post("/api/life-os/skills/sleep/conversations/launch",  # term-app-exempt: the Life OS API path
                       json={"action": "resume", "capture": capture, "open_if_running": True})
    assert resp.status_code == 200, resp.text
    assert resp.json()["conversation_action"] == "open"
    assert seen == {"skill": "sleep", "row": {"path": "sleep/c1.md", "revision": "r1", "agent": "claude", "sid": "aaaa"}}


def test_a_voice_send_is_audited_with_its_origin(webapp_client, _from_this_pc):
    client, _, overrides = webapp_client
    overrides["session"].send_input.return_value = {"ok": True, "reason": "ok", "submit_state": "confirmed"}
    resp = client.post("/api/claude-code/sessions/s1/input", json={"data": "hello", "submit": True},
                       headers={"X-Launcher-Origin": "voice"})
    assert resp.status_code == 200, resp.text
    logged = [c for c in overrides["audit"].session_log.call_args_list if c.args[1] == "input"]
    assert logged and logged[-1].kwargs["origin"] == "voice"

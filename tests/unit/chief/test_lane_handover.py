"""Handing a session to the chief and releasing it: who can move, which issue, and the two writes.

The registry and the mailbox are always under ``tmp_path``. fleet-config's
command is stood in for by one that edits the same file.
"""

from __future__ import annotations

import dataclasses
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from src import chief_session_end, instance_role
from src.chief.lanes import lane_handover
from tests._pc_trust import treat_testclient_as_pc


def _sess(**extra):
    return {"session_id": "s1", "kind": "pty", "agent": "claude", "alive": True, "label": "",
            "name": "repo-a", "project_dir": "<root>/repo-a", **extra}


@pytest.mark.parametrize("extra, managed, state", [
    ({}, set(), False),
    ({}, {"s1"}, True),
    ({}, None, None),
    ({"agent": "copilot"}, set(), None),
    ({"agent": "copilot"}, {"s1"}, True),
    ({"alive": False}, {"s1"}, None),
    ({"label": "telegram:home"}, set(), None),
    ({"label": "relay:home"}, set(), None),
    ({"label": "chief"}, set(), None),
    ({"name": "chief"}, {"s1"}, None),
    # A chief started by hand carries no label, only its own title.
    ({"project_dir": "<root>/fleet-config", "live_title": "* chief"}, set(), None),
    ({"project_dir": "<root>/fleet-config", "shared_name": "chief"}, set(), None),
])
def test_which_action_a_session_offers(extra, managed, state):
    assert lane_handover.managed_state(_sess(**extra), managed) is state


def _marker(number, owner, repo="repo-a"):
    return {f"{repo}#{number}": {"repo": repo, "number": number, "owner_session_id": owner}}


@pytest.mark.parametrize("folder, branch, rows, issue", [
    ("repo-a", "main", _marker(7, "s1"), ("repo-a", 7)),
    ("repo-a", "fix/58-late-poll", {}, ("repo-a", 58)),
    ("repo-a-wt-61", "main", {}, ("repo-a", 61)),
    ("repo-a", "main", {}, None),
    ("repo-a", None, {}, None),
    # The shared checkout is on another session's branch.
    ("repo-a", "fix/58-late-poll", _marker(58, "s2"), None),
])
def test_the_issue_a_session_names(monkeypatch, folder, branch, rows, issue):
    monkeypatch.setattr(lane_handover, "run_git", lambda *_a, **_k: branch)
    assert lane_handover.session_issue(_sess(project_dir=f"<root>/{folder}"), rows) == issue


@pytest.fixture
def lane(webapp_client, monkeypatch, tmp_path):
    treat_testclient_as_pc(monkeypatch)
    client, app, overrides = webapp_client
    registry, inbox = tmp_path / "chief-managed.json", tmp_path / "chief-inbox"
    app.state.webapp_config = dataclasses.replace(
        app.state.webapp_config, chief_managed_file=str(registry), chief_inbox_dir=str(inbox),
        sessions_state_file=str(tmp_path / "sessions-state.json"))
    chief = _sess(session_id="c1", label="chief", project_dir="<root>/fleet-config")
    live = [_sess(), chief]
    overrides["session"].list_sessions.side_effect = lambda *_a: [dict(s) for s in live]
    branch = {"name": "fix/58-late-poll"}
    monkeypatch.setattr(lane_handover, "run_git", lambda *_a, **_k: branch["name"])
    monkeypatch.setattr(instance_role, "canonical_instance", lambda *a, **k: (True, "canonical"))
    from app.webapp.routers.sessions import session_chief_lane as router
    monkeypatch.setattr(router, "session_client", overrides["session"])
    monkeypatch.setattr(router, "_resolve_repo_entry", lambda _cfg, _repo: SimpleNamespace(project_dir=tmp_path))

    def fake_registry(_dir, path, args):
        rows = json.loads(path.read_text("utf-8")) if path.exists() else {}
        if args[0] == "mark":
            rows[args[1]] = {"repo": args[2], "number": int(args[3])}
        else:
            del rows[args[1]]
        path.write_text(json.dumps(rows), encoding="utf-8")

    monkeypatch.setattr(lane_handover, "run_registry", fake_registry)

    def post(sid="s1", **body):
        return client.post(f"/api/claude-code/sessions/{sid}/chief-lane", json=body)

    def events():
        found = [json.loads(p.read_text("utf-8")) for p in sorted(inbox.glob("*.json"))]
        for path in inbox.glob("*.json"):
            path.unlink()
        return found

    return SimpleNamespace(client=client, post=post, events=events, registry=registry, inbox=inbox,
                           live=live, branch=branch)


def _session_ends(lane):
    """The mailbox events the reaper, a contract reader of the same registry, writes for s1."""
    chief_session_end.publish_session_ends(
        [SimpleNamespace(session_id="s1", agent="claude")], registry=lane.registry, inbox=lane.inbox)
    return [e["kind"] for e in lane.events()]


def test_a_handed_session_reports_to_the_mailbox_until_it_is_released(lane):
    assert _session_ends(lane) == []
    got = lane.post(action="hand").json()
    assert got == {"done": True, "managed": True, "repo": "repo-a", "number": 58, "event": "sent", "chief_live": True}
    (event,) = lane.events()
    assert {k: event[k] for k in ("v", "kind", "event", "launcher_sid", "repo", "number", "agent", "dispatch_id")} == {
        "v": 2, "kind": "lane-handed", "event": "LaneHanded", "launcher_sid": "s1", "repo": "repo-a",
        "number": 58, "agent": "claude", "dispatch_id": None}
    rows = lane.client.get("/api/claude-code/sessions").json()["sessions"]
    assert {s["session_id"]: s["chief_lane"] for s in rows} == {"s1": True, "c1": None}
    assert lane.post(action="hand").status_code == 409

    marks = json.loads(lane.registry.read_text("utf-8"))
    marks["s1"]["dispatch_id"] = "d1"
    lane.registry.write_text(json.dumps(marks), encoding="utf-8")
    assert lane.post(action="release").json()["managed"] is False
    (event,) = lane.events()
    assert (event["kind"], event["repo"], event["number"], event["dispatch_id"]) == (
        "lane-released", "repo-a", 58, "d1")
    assert _session_ends(lane) == []
    assert lane.post(action="release").status_code == 409


def test_a_managed_session_is_the_one_the_mailbox_hears(lane):
    lane.post(action="hand")
    lane.events()
    assert _session_ends(lane) == ["session-end"]


def test_no_readable_issue_asks_and_changes_nothing(lane):
    lane.branch["name"] = "main"
    assert lane.post(action="hand").json() == {"done": False, "needs_issue": True, "repo": "repo-a"}
    assert not lane.registry.exists() and lane.events() == []
    assert lane.post(action="hand", number=12).json()["number"] == 12


@pytest.mark.parametrize("sid, body, status", [
    ("s1", {"action": "take"}, 400),
    ("s1", {"action": "hand", "number": 0}, 400),
    ("s1", {"action": "hand", "number": True}, 400),
    ("c1", {"action": "hand"}, 409),
    ("gone", {"action": "hand"}, 404),
])
def test_refusals_write_nothing(lane, sid, body, status):
    assert lane.post(sid, **body).status_code == status
    assert not lane.registry.exists() and lane.events() == []


def test_an_unreadable_registry_is_left_alone(lane):
    lane.registry.write_text("{not json", encoding="utf-8")
    assert lane.post(action="hand").status_code == 503
    assert lane.registry.read_text("utf-8") == "{not json" and lane.events() == []


def test_a_failed_mark_tells_the_chief_nothing(lane, monkeypatch):
    def broken(*_a):
        raise lane_handover.HandoverError("chief_managed.py exited 1: no")
    monkeypatch.setattr(lane_handover, "run_registry", broken)
    assert lane.post(action="hand").status_code == 502
    assert lane.events() == []


def test_the_registry_command_writes_beside_the_file_this_launcher_reads(monkeypatch, tmp_path):
    seen = {}

    def fake_run(argv, **kw):
        seen.update(argv=argv, env=kw["env"])
        return SimpleNamespace(returncode=seen["code"], stdout="", stderr="usage\nERROR=locked\n")

    monkeypatch.setattr(lane_handover.subprocess, "run", fake_run)
    seen["code"] = 0
    lane_handover.run_registry(Path("fc"), tmp_path / "chief-managed.json", ["unmark", "s1"])
    assert seen["argv"][-2:] == ["unmark", "s1"]
    assert seen["env"]["CLAUDE_HOOKS_STATE_DIR"] == str(tmp_path)
    seen["code"] = 1
    with pytest.raises(lane_handover.HandoverError, match="exited 1: ERROR=locked"):
        lane_handover.run_registry(Path("fc"), tmp_path / "chief-managed.json", ["unmark", "s1"])

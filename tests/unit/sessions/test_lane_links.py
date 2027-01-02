"""A session menu's Issue and Brief: the issue's page on its repo's own host, and
the brief its lane was started with.

Every repo, host and id here is synthetic.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

import pytest

from src.chief.lanes import dispatch_brief, playbooks
from src.scanner import issue_url
from tests._pc_trust import treat_testclient_as_pc

_BRIEF = "/api/claude-code/sessions/{}/brief"


def _checkout(folder: Path, remote: str | None) -> Path:
    git_dir = folder / ".git"
    git_dir.mkdir(parents=True)
    origin = f'[remote "origin"]\n\turl = {remote}\n' if remote else ""
    (git_dir / "config").write_text("[core]\n\tbare = false\n" + origin, encoding="utf-8")
    return folder


@pytest.mark.parametrize("remote,url", [
    ("https://github.com/owner/repo.git", "https://github.com/owner/repo/issues/7"),
    ("git@github.com:owner/repo.git", "https://github.com/owner/repo/issues/7"),
    ("https://gitlab.com/group/sub/repo.git", "https://gitlab.com/group/sub/repo/-/issues/7"),
    ("git@git.example.com:group/repo.git", "https://git.example.com/group/repo/-/issues/7"),
    ("ssh://git@git.example.com:2222/group/repo.git", "https://git.example.com/group/repo/-/issues/7"),
    ("http://git.example.com:8080/group/repo", "http://git.example.com:8080/group/repo/-/issues/7"),
    # A token in the remote never reaches the page.
    ("https://user:secret@git.example.com/group/repo.git", "https://git.example.com/group/repo/-/issues/7"),
    # An SSH alias and a local path name no web host.
    ("git@work:group/repo.git", None),
    ("C:/mirrors/repo.git", None),
    (None, None),
])
def test_an_issue_opens_on_the_host_its_remote_names(tmp_path, remote, url):
    assert issue_url(_checkout(tmp_path / "repo", remote), 7) == url


def test_a_linked_worktree_reads_the_main_checkouts_remote(tmp_path):
    main = _checkout(tmp_path / "repo", "git@git.example.com:group/repo.git")
    own = main / ".git" / "worktrees" / "repo-wt-7"
    own.mkdir(parents=True)
    (own / "commondir").write_text("../..\n", encoding="utf-8")
    worktree = tmp_path / "repo-wt-7"
    worktree.mkdir()
    (worktree / ".git").write_text(f"gitdir: {own.as_posix()}\n", encoding="utf-8")
    assert issue_url(worktree, 7) == "https://git.example.com/group/repo/-/issues/7"


@pytest.fixture
def lanes(webapp_client, monkeypatch, tmp_path):
    """s1 works on proj#7 with a brief, s2 on proj#8 without one, s3 on nothing."""
    client, app, overrides = webapp_client
    treat_testclient_as_pc(monkeypatch)
    monkeypatch.setattr(dispatch_brief, "BRIEFS_DIR", tmp_path / "briefs")
    playbooks.record_lane_brief("proj", 7, "## Scope\nmenus only")
    cfg = app.state.webapp_config
    _checkout(Path(cfg.projects_dir) / "proj", "https://github.com/owner/proj.git")
    overrides["session"].list_sessions.return_value = [
        {"session_id": sid, "kind": "pty", "agent": "claude", "alive": True,
         "project_dir": str(Path(cfg.projects_dir) / "proj")} for sid in ("s1", "s2", "s3")]
    now = datetime.now(timezone.utc).isoformat()
    Path(cfg.sessions_state_file).with_name("active-issues.json").write_text(json.dumps({
        f"proj#{number}": {"repo": "proj", "number": number, "branch": f"feat/{number}-x",
                           "started_at": now, "owner_session_id": sid}
        for sid, number in (("s1", 7), ("s2", 8))}), encoding="utf-8")
    return client


def test_the_session_list_says_what_each_menu_can_open(lanes):
    rows = lanes.get("/api/claude-code/sessions").json()["sessions"]
    assert {r["session_id"]: (r["issue_url"], r["has_brief"]) for r in rows} == {
        "s1": ("https://github.com/owner/proj/issues/7", True),
        "s2": ("https://github.com/owner/proj/issues/8", False),
        "s3": (None, False),
    }


def test_the_brief_route_returns_the_text_or_says_what_is_missing(lanes):
    found = lanes.get(_BRIEF.format("s1"))
    assert found.status_code == 200
    assert found.json() == {"issue": "proj#7", "text": "## Scope\nmenus only"}
    no_brief, no_issue = lanes.get(_BRIEF.format("s2")), lanes.get(_BRIEF.format("s3"))
    assert (no_brief.status_code, no_issue.status_code) == (404, 404)
    assert no_brief.json()["detail"] != no_issue.json()["detail"]


def test_the_brief_route_is_refused_off_the_tailnet(webapp_client):
    client, _, _ = webapp_client
    assert client.get(_BRIEF.format("s1")).status_code == 403


def test_the_key_list_is_read_again_only_when_the_ledger_changes(monkeypatch, tmp_path):
    monkeypatch.setattr(dispatch_brief, "BRIEFS_DIR", tmp_path / "briefs")
    playbooks.record_lane_brief("proj", 7, "a")
    reads = []
    real = playbooks._read_dict
    monkeypatch.setattr(playbooks, "_read_dict", lambda *a: reads.append(a) or real(*a))
    assert playbooks.lane_brief_keys() == playbooks.lane_brief_keys() == ["proj#7"]
    assert len(reads) == 1
    playbooks.record_lane_brief("proj", 8, "b")
    assert playbooks.lane_brief_keys() == ["proj#7", "proj#8"]

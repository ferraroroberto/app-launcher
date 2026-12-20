"""The session ⋮ menu's Show repo diff (#3256): git's view of the folder the
session runs in, read-only, for the session-host's row only.

Every path and id here is synthetic.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from src.subprocess_flags import NO_WINDOW
from tests._pc_trust import treat_testclient_as_pc

_BASE = "/api/claude-code/sessions/s1/repo-changes"


@pytest.fixture
def _bypass_gate(monkeypatch):
    treat_testclient_as_pc(monkeypatch)


def _git(folder: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args],
        cwd=folder, check=True, capture_output=True, creationflags=NO_WINDOW,
    )


def _serve(overrides, folder: Path) -> None:
    overrides["session"].list_sessions.return_value = [{
        "session_id": "s1", "kind": "pty", "agent": "claude", "alive": True,
        "project_dir": str(folder), "started_at": 1_789_000_000,
    }]


def test_repo_diff_routes_are_passkey_and_refused_off_tailnet(webapp_client):
    from src.middleware import _terminal_guard_level
    assert _terminal_guard_level(_BASE) == "passkey"
    assert _terminal_guard_level(_BASE + "/diff") == "passkey"
    client, _, _ = webapp_client
    assert client.get(_BASE).status_code == 403
    assert client.get(_BASE + "/diff?path=a.txt").status_code == 403


def test_it_lists_the_checkouts_changes_whoever_made_them(webapp_client, _bypass_gate, tmp_path):
    client, _, overrides = webapp_client
    folder = tmp_path / "wt"
    folder.mkdir()
    _git(folder, "init", "-q")
    (folder / "kept.txt").write_text("one\n", encoding="utf-8")
    (folder / "gone.txt").write_text("bye\n", encoding="utf-8")
    _git(folder, "add", ".")
    _git(folder, "-c", "commit.gpgsign=false", "commit", "--no-verify", "-q", "-m", "init")
    (folder / "kept.txt").write_text("one\ntwo\n", encoding="utf-8")
    (folder / "gone.txt").unlink()
    _serve(overrides, folder)
    body = client.get(_BASE).json()
    assert {f["path"]: f["status"] for f in body["files"]} == {"kept.txt": "M", "gone.txt": "D"}
    diff = client.get(_BASE + "/diff", params={"path": "kept.txt"}).json()
    assert "+two" in diff["diff"]
    assert client.get(_BASE + "/diff", params={"path": "../escape"}).status_code == 400


def test_a_folder_that_is_not_a_repo_or_a_gone_session_is_its_own_answer(webapp_client, _bypass_gate, tmp_path):
    client, _, overrides = webapp_client
    _serve(overrides, tmp_path)
    assert client.get(_BASE).status_code == 409
    overrides["session"].list_sessions.return_value = []
    assert client.get(_BASE).status_code == 404

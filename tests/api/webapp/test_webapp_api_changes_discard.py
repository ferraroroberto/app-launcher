"""Show changes' discard: ``POST /api/claude-code/changes/{id}/discard``.

Real tiny repos through the FastAPI app. The Recycle Bin is swapped for a
recorder that moves the file aside, so no test fills the owner's real bin.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path
from typing import List

import pytest

from src.middleware import _terminal_guard_level
from src.session_view import git_discard
from src.subprocess_flags import NO_WINDOW
from tests.api.webapp.test_webapp_api_changes import _git, _make_project


@pytest.fixture
def _bypass_gate(monkeypatch):
    """Treat the TestClient as loopback, so the passkey gate lets it through."""
    from src import middleware
    monkeypatch.setattr(
        middleware.trust, "LOOPBACK_HOSTS",
        frozenset({"testclient", "127.0.0.1", "::1", "localhost"}),
    )


@pytest.fixture
def recycled(monkeypatch, tmp_path) -> List[Path]:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    moved: List[Path] = []

    def fake(target: Path) -> None:
        moved.append(target)
        os.replace(target, bin_dir / f"{len(moved)}-{target.name}")

    monkeypatch.setattr(git_discard, "recycle", fake)
    return moved


def _status(project: Path) -> str:
    return subprocess.run(
        ["git", "-C", str(project), "status", "--porcelain"],
        check=True, capture_output=True, text=True, creationflags=NO_WINDOW,
    ).stdout


def _discard(client, project_id: str, paths):
    return client.post(f"/api/claude-code/changes/{project_id}/discard", json={"paths": paths})


def test_classified_passkey_and_refused_off_tailnet(webapp_client):
    client, app, _ = webapp_client
    _make_project(app, "alpha")
    assert _terminal_guard_level("/api/claude-code/changes/alpha/discard") == "passkey"
    assert _discard(client, "alpha", ["a.txt"]).status_code == 403


def test_tracked_file_goes_back_to_head(webapp_client, _bypass_gate, recycled):
    client, app, _ = webapp_client
    project = _make_project(app, "alpha")
    (project / "a.txt").write_text("edited\n", encoding="utf-8")
    _git(project, "add", "a.txt")
    (project / "a.txt").write_text("edited again\n", encoding="utf-8")

    resp = _discard(client, "alpha", ["a.txt"])

    assert resp.status_code == 200
    assert resp.json() == {"ok": True, "restored": ["a.txt"], "recycled": [], "skipped": [], "failed": []}
    assert (project / "a.txt").read_text(encoding="utf-8") == "one\n"
    assert _status(project) == "" and recycled == []


def test_untracked_and_staged_new_files_go_to_the_recycle_bin(webapp_client, _bypass_gate, recycled):
    client, app, _ = webapp_client
    project = _make_project(app, "alpha")
    (project / "tmp.txt").write_text("scratch\n", encoding="utf-8")
    (project / "added.txt").write_text("new\n", encoding="utf-8")
    _git(project, "add", "added.txt")

    body = _discard(client, "alpha", ["tmp.txt", "added.txt"]).json()

    assert sorted(body["recycled"]) == ["added.txt", "tmp.txt"] and body["ok"]
    assert sorted(p.name for p in recycled) == ["added.txt", "tmp.txt"]
    assert _status(project) == ""


def test_discard_all_takes_exactly_the_confirmed_list(webapp_client, _bypass_gate, recycled):
    """Tracked + untracked in one call; a file the panel never showed stays."""
    client, app, _ = webapp_client
    project = _make_project(app, "alpha")
    (project / "a.txt").write_text("edited\n", encoding="utf-8")
    (project / "sub").mkdir()
    (project / "sub" / "u.txt").write_text("u\n", encoding="utf-8")
    (project / "later.txt").write_text("appeared after the panel\n", encoding="utf-8")

    body = _discard(client, "alpha", ["a.txt", "sub/u.txt"]).json()

    assert body["restored"] == ["a.txt"] and body["recycled"] == ["sub/u.txt"]
    assert (project / "later.txt").exists()
    assert _status(project).strip() == "?? later.txt"


def test_ignored_and_clean_files_are_skipped_untouched(webapp_client, _bypass_gate, recycled):
    client, app, _ = webapp_client
    project = _make_project(app, "alpha")
    (project / ".gitignore").write_text("secret.env\n", encoding="utf-8")
    _git(project, "add", ".gitignore")
    _git(project, "commit", "-q", "-m", "ignore")
    (project / "secret.env").write_text("keep me\n", encoding="utf-8")

    body = _discard(client, "alpha", ["secret.env", "a.txt"]).json()

    assert body["skipped"] == ["secret.env", "a.txt"] and body["recycled"] == []
    assert (project / "secret.env").read_text(encoding="utf-8") == "keep me\n"


def _fail_restore(monkeypatch, stderr: str) -> List[str]:
    """``git restore`` answers ``stderr``, the rest runs for real; returns the commands asked for."""
    real, asked = git_discard.run_git_proc, []

    def fake(repo, args, **kwargs):
        asked.append(args[1])
        if args[1] == "restore":
            return subprocess.CompletedProcess(args, 1, "", stderr)
        return real(repo, args, **kwargs)

    monkeypatch.setattr(git_discard, "run_git_proc", fake)
    return asked


def test_a_git_without_restore_falls_back_to_checkout_head(webapp_client, _bypass_gate, recycled, monkeypatch):
    client, app, _ = webapp_client
    project = _make_project(app, "alpha")
    (project / "c.txt").write_text("three\n", encoding="utf-8")
    _git(project, "add", "c.txt")
    _git(project, "commit", "-q", "-m", "c")
    (project / "a.txt").write_text("edited\n", encoding="utf-8")
    _git(project, "add", "a.txt")
    _git(project, "mv", "c.txt", "moved.txt")
    (project / "added.txt").write_text("new\n", encoding="utf-8")
    _git(project, "add", "added.txt")
    _fail_restore(monkeypatch, "git: 'restore' is not a git command. See 'git --help'.\n")

    body = _discard(client, "alpha", ["a.txt", "moved.txt", "added.txt"]).json()

    assert body["failed"] == [] and sorted(body["restored"]) == ["a.txt", "c.txt"]
    assert sorted(body["recycled"]) == ["added.txt", "moved.txt"]
    assert (project / "a.txt").read_text(encoding="utf-8") == "one\n"
    assert (project / "c.txt").read_text(encoding="utf-8") == "three\n"
    assert _status(project) == ""


def test_any_other_restore_error_fails_without_a_fallback(webapp_client, _bypass_gate, recycled, monkeypatch):
    client, app, _ = webapp_client
    project = _make_project(app, "alpha")
    (project / "a.txt").write_text("edited\n", encoding="utf-8")
    asked = _fail_restore(monkeypatch, "fatal: Unable to create index.lock: File exists.\n")

    body = _discard(client, "alpha", ["a.txt"]).json()

    assert [f["path"] for f in body["failed"]] == ["a.txt"] and body["restored"] == []
    assert "checkout" not in asked
    assert (project / "a.txt").read_text(encoding="utf-8") == "edited\n"


@pytest.mark.parametrize("bad", ["../outside.txt", "C:/Windows/win.ini", "/etc/passwd", "sub/../../x"])
def test_a_bad_path_is_400_and_nothing_is_touched(webapp_client, _bypass_gate, recycled, bad):
    client, app, _ = webapp_client
    project = _make_project(app, "alpha")
    (project / "a.txt").write_text("edited\n", encoding="utf-8")

    resp = _discard(client, "alpha", ["a.txt", bad])

    assert resp.status_code == 400
    assert (project / "a.txt").read_text(encoding="utf-8") == "edited\n"


def test_a_symlink_out_of_the_project_is_400(webapp_client, _bypass_gate, recycled, tmp_path):
    client, app, _ = webapp_client
    project = _make_project(app, "alpha")
    outside = tmp_path / "outside.txt"
    outside.write_text("x\n", encoding="utf-8")
    try:
        (project / "link.txt").symlink_to(outside)
    except OSError:
        pytest.skip("this host cannot create symlinks")

    assert _discard(client, "alpha", ["link.txt"]).status_code == 400
    assert outside.exists() and recycled == []


@pytest.mark.parametrize("body", [{}, {"paths": []}, {"paths": "a.txt"}, {"paths": [1]}])
def test_a_malformed_body_is_400(webapp_client, _bypass_gate, body):
    client, app, _ = webapp_client
    _make_project(app, "alpha")
    assert client.post("/api/claude-code/changes/alpha/discard", json=body).status_code == 400


def test_the_changes_list_names_the_project_folder(webapp_client):
    client, app, _ = webapp_client
    project = _make_project(app, "alpha")
    assert client.get("/api/claude-code/changes/alpha").json()["dir"] == str(project)

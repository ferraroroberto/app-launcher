"""The git-status scan spawns git only for what moved.

Real repos in tmp_path; every ``git`` spawn is counted through the shared
runner. The working tree is not fingerprinted, so the dirty flag must still
follow an edit that touches nothing under ``.git``.
"""

from __future__ import annotations

import shutil
import subprocess
import time
from pathlib import Path

import pytest

from src import git_upstream, git_utils
from src.git_upstream import ref_memo
from src.scanner import git_status
from src.subprocess_flags import NO_WINDOW

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="git not on PATH")


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        check=True, capture_output=True, text=True, creationflags=NO_WINDOW, timeout=30,
    ).stdout.strip()


def _commit(repo: Path, name: str) -> None:
    (repo / name).write_text("x\n", encoding="utf-8")
    _git(repo, "add", name)
    _git(repo, "commit", "--no-verify", "-q", "-m", name)


@pytest.fixture(autouse=True)
def _settled(monkeypatch):
    """Treat every file as old enough to trust, and start with nothing kept."""
    monkeypatch.setattr(ref_memo, "_RACY_NS", 0)
    monkeypatch.setattr(ref_memo, "_memo", {})
    monkeypatch.setattr(git_upstream, "_fetches", {})


@pytest.fixture
def spawns(monkeypatch):
    calls = []
    real_run = subprocess.run

    def counting_run(argv, **kw):
        calls.append(list(argv))
        return real_run(argv, **kw)

    monkeypatch.setattr(git_utils.subprocess, "run", counting_run)
    return calls


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """A repo on ``main`` with an ``origin`` remote whose tracking ref equals main."""
    path = tmp_path / "repo"
    path.mkdir()
    _git(path, "init", "-q", "-b", "main")
    _git(path, "config", "user.email", "t@example.com")
    _git(path, "config", "user.name", "Test")
    _commit(path, "a.txt")
    _git(path, "remote", "add", "origin", str(tmp_path / "nowhere.git"))
    _git(path, "update-ref", "refs/remotes/origin/main", "HEAD")
    time.sleep(0.05)
    return path


def _scan_once(repo: Path):
    status = git_status(repo)
    return status, git_upstream.upstream_state(repo, status.default_branch)


def test_an_unchanged_repo_costs_one_git_spawn_after_the_first_scan(repo, spawns):
    first_status, first_upstream = _scan_once(repo)
    assert len(spawns) > 1
    spawns.clear()

    status, upstream = _scan_once(repo)

    assert [c[3] for c in spawns] == ["status"]
    assert (status, upstream) == (first_status, first_upstream)
    assert upstream.state == git_upstream.UNCHECKED


def test_a_moved_ref_is_read_again(repo, spawns):
    _scan_once(repo)
    time.sleep(0.05)
    _commit(repo, "b.txt")
    spawns.clear()

    _status, upstream = _scan_once(repo)

    assert (upstream.ahead, upstream.behind) == (1, 0)
    assert any(c[3] == "rev-list" for c in spawns)


def test_a_new_remote_ref_is_read_again(repo, spawns):
    """A fetch writes origin/<default> through a rename into the remotes directory."""
    _scan_once(repo)
    time.sleep(0.05)
    _commit(repo, "b.txt")
    _git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")
    spawns.clear()

    _status, upstream = _scan_once(repo)

    assert (upstream.ahead, upstream.behind) == (0, 0)


def test_a_removed_origin_is_read_again(repo, spawns):
    assert git_upstream.has_origin(repo) is True
    time.sleep(0.05)
    _git(repo, "remote", "remove", "origin")

    assert git_upstream.has_origin(repo) is False


def test_a_repo_with_no_origin_is_remembered(tmp_path, spawns):
    path = tmp_path / "local"
    path.mkdir()
    _git(path, "init", "-q", "-b", "main")
    time.sleep(0.05)
    assert git_upstream.has_origin(path) is False
    spawns.clear()

    assert git_upstream.has_origin(path) is False
    assert spawns == []


def test_the_dirty_flag_follows_an_edit_the_refs_cannot_see(repo, spawns):
    assert git_status(repo).dirty is False
    (repo / "a.txt").write_text("changed\n", encoding="utf-8")
    assert git_status(repo).dirty is True
    (repo / "new.txt").write_text("n\n", encoding="utf-8")
    _git(repo, "checkout", "--", "a.txt")
    assert git_status(repo).dirty is True


def test_a_failed_probe_is_not_remembered(repo, monkeypatch):
    calls = []

    def flaky(*_a, **_k):
        calls.append(1)
        return None

    monkeypatch.setattr(git_upstream, "run_git_proc", flaky)
    assert git_upstream.has_origin(repo) is False
    assert git_upstream.has_origin(repo) is False
    assert len(calls) == 2


def test_a_just_written_ref_is_not_trusted(repo, spawns, monkeypatch):
    monkeypatch.setattr(ref_memo, "_RACY_NS", 3_600_000_000_000)
    _scan_once(repo)
    spawns.clear()

    _scan_once(repo)

    assert len(spawns) > 1


def test_a_linked_worktree_is_fingerprinted_from_the_common_dir(repo, tmp_path, spawns):
    linked = tmp_path / "linked"
    _git(repo, "worktree", "add", "-q", "-b", "side", str(linked))
    time.sleep(0.05)
    assert ref_memo.ref_fingerprint(linked) is not None
    _scan_once(linked)
    spawns.clear()

    _scan_once(linked)

    assert [c[3] for c in spawns] == ["status"]


def test_a_folder_without_git_has_no_fingerprint(tmp_path):
    assert ref_memo.ref_fingerprint(tmp_path) is None

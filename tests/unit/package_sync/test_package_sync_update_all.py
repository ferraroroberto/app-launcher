"""Update all (majors merge on a pass) and closing the bot PRs a repo has moved past.

Git, the gate, the merge and the push run for real on throwaway repos; GitHub is a fake that
answers the ``gh`` calls from memory and serves files from the repo's own bare origin.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Dict, List

import pytest

from src.clients import github
from src.package_sync import move as move_mod
from src.package_sync import pins
from src.package_sync.move import Context, decide, move
from src.package_sync.run import run_all
from src.package_sync.superseded import close_superseded
from src.progress.run_tracker import RunProgress
from tests._git_helper import GIT_HEAVY, git
from tests._package_sync_repos import (
    PIN,
    PKG,
    gate_line,
    isolate_git,
    make_repo,
    make_source,
    row_of,
)

pytestmark = GIT_HEAVY
VERSIONS = ["1.0.0", "1.0.1", "1.1.0", "2.0.0"]


class FakeGitHub:
    """One repo's pull requests; ``fails`` names the calls that are refused."""

    def __init__(self, origins: Path) -> None:
        self.origins = origins
        self.prs: Dict[int, Dict[str, Any]] = {}
        self.fails: set = set()
        self.close_is_ignored = False
        self.comments: List[str] = []
        self.deleted: List[str] = []

    def add(self, number: int, head: str, *, base: str = "main", fork: bool = False) -> None:
        self.prs[number] = {"number": number, "headRefName": head, "baseRefName": base,
                            "isCrossRepository": fork, "state": "OPEN"}

    def __call__(self, args, **_kwargs) -> str:
        args = list(args)
        call = " ".join(args[:2])
        if call in self.fails:
            raise github.GhError(f"gh {call} exited 1: refused")
        if call == "pr list":
            return json.dumps([p for p in self.prs.values() if p["state"] == "OPEN"])
        if call == "pr close":
            self.comments.append(args[args.index("--comment") + 1])
            if not self.close_is_ignored:
                self.prs[int(args[2])]["state"] = "CLOSED"
            return ""
        if call == "pr view":
            return json.dumps({"state": self.prs[int(args[2])]["state"]})
        if call == "api -X":
            self.deleted.append(args[-1].split("/git/refs/heads/")[1])
            return ""
        if call == "api -H":
            repo, path, ref = re.fullmatch(r"repos/me/([^/]+)/contents/(.+)\?ref=(.+)", args[-1]).groups()
            return git(self.origins / f"{repo}.git", "show", f"{ref}:{path}")
        raise AssertionError(f"unexpected gh call: {args}")


@pytest.fixture(autouse=True)
def _own_git(tmp_path, monkeypatch):
    isolate_git(tmp_path, monkeypatch)
    origins = str(tmp_path / "origins").replace("\\", "/")
    with (tmp_path / "gitconfig").open("a", encoding="utf-8") as fh:
        fh.write(f'[url "{origins}/"]\n\tinsteadOf = https://github.com/me/\n')
    monkeypatch.setattr(move_mod, "_install", lambda row, spec, ctx: "")


@pytest.fixture
def gh(tmp_path, monkeypatch) -> FakeGitHub:
    fake = FakeGitHub(tmp_path / "origins")
    monkeypatch.setattr(github, "_run_gh", fake)
    return fake


def _repo(tmp_path: Path, source: Path, name: str = "sample-app", **over: Any) -> Path:
    repo = make_repo(tmp_path, source, name=name, **over)
    git(repo, "remote", "set-url", "origin", f"https://github.com/me/{name}.git")
    return repo


def _ctx(tmp_path: Path, **over: Any) -> Context:
    return Context(sessions=lambda: [], processes=lambda: [], journal_file=tmp_path / "journal.jsonl",
                   log_dir=tmp_path / "logs", github_owner="me", **over)


def _run(tmp_path: Path, repos: List[Path], target=None, **over: Any) -> List[Dict[str, Any]]:
    progress = RunProgress()
    progress.begin(len(repos))
    return run_all([(row_of(r), target) for r in repos], _ctx(tmp_path, **over), progress, tmp_path)


def _pin_on(repo: Path, ref: str) -> str:
    return pins.pinned(PKG, git(repo, "show", f"{ref}:requirements.txt"))


def test_update_all_merges_a_passing_major_and_keeps_a_failing_one(tmp_path, gh):
    src = make_source(tmp_path)
    passes = _repo(tmp_path, src, name="passes")
    fails = _repo(tmp_path, src, name="refuses", gate=gate_line(1, out="docs ratchet: FAIL"))
    out = _run(tmp_path, [passes, fails], merge_all=True)
    assert [r["outcome"] for r in out] == ["merged", "failed"], out
    assert out[0]["kind"] == "major" and _pin_on(tmp_path / "origins" / "passes.git", "main") == "2.0.0"
    assert "docs ratchet: FAIL" in out[1]["reason"] and _pin_on(fails, "main") == "1.0.0"
    assert git(fails, "branch", "--list", out[1]["branch"])


def test_update_all_merges_nothing_where_the_settings_are_unreadable():
    assert decide("major", False, True)[0] and decide("minor", False, True)[0]
    assert not decide("major", None, True)[0]


def test_update_all_takes_over_the_moves_that_were_waiting(tmp_path, gh):
    """A Sync leaves a passing major on its branch, and the bot may have its own: neither holds Update all."""
    repo = _repo(tmp_path, make_source(tmp_path), auto_merge=True)
    assert _run(tmp_path, [repo])[0]["outcome"] == "open"
    git(repo, "push", "-q", "origin", "main:ratchets-bump/v2.0.0")
    gh.add(7, "ratchets-bump/v2.0.0")
    assert _run(tmp_path, [repo])[0]["outcome"] == "skipped"
    res = _run(tmp_path, [repo], merge_all=True)[0]
    assert res["outcome"] == "merged" and _pin_on(repo, "main") == "2.0.0"
    assert res["prs"][0]["state"] == "closed" and gh.deleted == ["ratchets-bump/v2.0.0"]


def test_a_waiting_branch_with_someones_work_on_it_is_never_cut_again(tmp_path, gh):
    repo = _repo(tmp_path, make_source(tmp_path), auto_merge=True)
    branch = move(row_of(repo), "2.0.0", VERSIONS, _ctx(tmp_path)).branch
    git(repo, "checkout", "-q", branch)
    (repo / "fix.txt").write_text("by hand", encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "a fix")
    git(repo, "checkout", "-q", "main")
    res = move(row_of(repo), "2.0.0", VERSIONS, _ctx(tmp_path, merge_all=True))
    assert res.outcome == "skipped" and "more than the pin" in res.reason
    assert git(repo, "show", f"{branch}:fix.txt") == "by hand"


@pytest.mark.parametrize("merge_all", [False, True])
def test_a_pin_newer_than_every_release_is_never_moved_back(tmp_path, gh, merge_all):
    repo = _repo(tmp_path, make_source(tmp_path, ("1.0.0", "1.1.0")), pinned="1.2.0", auto_merge=True)
    res = _run(tmp_path, [repo], merge_all=merge_all)[0]
    assert res["outcome"] == "unknown" and "newer than every release" in res["reason"]
    assert _pin_on(repo, "main") == "1.2.0"


def test_only_the_bots_superseded_prs_are_closed(tmp_path, gh):
    repo = _repo(tmp_path, make_source(tmp_path), pinned="1.1.0")
    gh.add(1, "ratchets-bump/v1.0.1")
    gh.add(2, "ratchets-bump/v1.1.0")
    gh.add(3, "ratchets-bump/v2.0.0")
    gh.add(4, "ratchets-bump/v1.0.1", fork=True)
    gh.add(5, "ratchets-bump/v1.0.1", base="release")
    gh.add(6, "helpers-bump/v1.0.1")
    gh.add(7, "ratchets-bump/v1.0.1-notes")
    out = close_superseded(row_of(repo), "me")
    assert [(p["number"], p["state"]) for p in out] == [(1, "closed"), (2, "closed")]
    assert gh.comments == ["superseded by v1.1.0"] * 2
    assert gh.deleted == ["ratchets-bump/v1.0.1", "ratchets-bump/v1.1.0"]
    assert close_superseded(row_of(repo), "someone-else") == []


def test_a_pin_that_was_never_pushed_closes_nothing(tmp_path, gh):
    repo = _repo(tmp_path, make_source(tmp_path))
    (repo / "requirements.txt").write_text(PIN.format(v="1.1.0") + "\n", encoding="utf-8")
    git(repo, "commit", "-q", "-am", "local only")
    gh.add(1, "ratchets-bump/v1.1.0")
    assert row_of(repo).pinned == "1.1.0" and close_superseded(row_of(repo), "me") == []
    assert gh.comments == []


@pytest.mark.parametrize("fails, ignored", [
    ({"pr list"}, False), ({"api -H"}, False), ({"pr close"}, False), ({"pr view"}, False), (set(), True),
])
def test_a_close_that_is_not_confirmed_is_unknown_and_keeps_the_branch(tmp_path, gh, fails, ignored):
    repo = _repo(tmp_path, make_source(tmp_path), pinned="2.0.0")
    gh.add(1, "ratchets-bump/v1.1.0")
    gh.fails, gh.close_is_ignored = fails, ignored
    res = _run(tmp_path, [repo])[0]
    assert res["outcome"] == "current" and [p["state"] for p in res["prs"]] == ["unknown"]
    assert res["prs"][0]["note"] in res["reason"] and "closed PR" not in res["reason"]
    assert gh.deleted == []


def test_a_branch_that_stays_after_the_close_is_said(tmp_path, gh):
    repo = _repo(tmp_path, make_source(tmp_path), pinned="2.0.0")
    gh.add(1, "ratchets-bump/v1.1.0")
    gh.fails = {"api -X"}
    res = _run(tmp_path, [repo])[0]
    assert res["prs"][0]["state"] == "closed" and "was not deleted" in res["reason"]


def test_a_revert_closes_no_pull_request(tmp_path, gh):
    repo = _repo(tmp_path, make_source(tmp_path), pinned="1.1.0", auto_merge=True)
    gh.add(1, "ratchets-bump/v1.0.0")
    res = _run(tmp_path, [repo], target="1.0.1")[0]
    assert res["outcome"] == "merged" and res["prs"] == [] and gh.comments == []

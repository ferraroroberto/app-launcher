"""The Packages card's payload: nothing that could not be read ever shows as current or "no PR"."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict

import pytest

from src.package_sync import listing as listing_mod
from src.package_sync.pins import SourceError
from tests._git_helper import git
from tests._package_sync_repos import PIN, isolate_git, make_repo

PIN = "fleet-ratchets @ https://example.invalid/ratchets-v{v}/fleet_ratchets-{v}-py3-none-any.whl"


def _repo(root: Path, name: str, version: str, *, owner: str = "me", fleet: str = "") -> Path:
    repo = root / name
    (repo / ".git").mkdir(parents=True)
    (repo / ".git" / "config").write_text(
        f'[remote "origin"]\n\turl = https://github.com/{owner}/{name}.git\n', encoding="utf-8")
    (repo / "requirements.txt").write_text(PIN.format(v=version) + "\n", encoding="utf-8")
    if fleet:
        (repo / ".fleet.toml").write_text(fleet, encoding="utf-8")
    return repo


def _github(**over: Any) -> Dict[str, Any]:
    now = datetime.now(timezone.utc).isoformat()
    return {"fetched_at": now, "error": None, "prs": [], **over}


def _pr(repo: str, to: str = "1.1.0") -> Dict[str, Any]:
    return {"repo": repo, "number": 7, "url": "https://example.invalid/7", "title": f"chore: bump fleet-ratchets to {to}"}


@pytest.fixture(autouse=True)
def _fresh_cache(monkeypatch):
    monkeypatch.setattr(listing_mod, "_versions_cache", {})


def _listing(root: Path, github: Dict[str, Any]) -> Dict[str, Any]:
    pinned = listing_mod.rows(str(root), [])
    return listing_mod.listing(pinned, root, github, "me", 50, False)


def test_rows_state_each_pin_and_its_bump_pr(tmp_path, monkeypatch):
    monkeypatch.setattr(listing_mod, "released_versions", lambda *a: ["1.0.0", "1.1.0"])
    _repo(tmp_path, "behind", "1.0.0", fleet="[ratchets_update]\n")
    _repo(tmp_path, "current", "1.1.0", fleet="[ratchets_update\n")
    _repo(tmp_path, "ahead", "2.0.0", owner="someone-else")
    worktree = _repo(tmp_path, "behind-wt-1", "1.0.0")
    (worktree / ".git" / "config").unlink()
    (worktree / ".git").rmdir()
    (worktree / ".git").write_text("gitdir: elsewhere\n", encoding="utf-8")

    body = _listing(tmp_path, _github(prs=[_pr("behind")]))
    by_name = {r["name"]: r for r in body["repos"]}

    assert sorted(by_name) == ["ahead", "behind", "current"]
    assert (by_name["behind"]["state"], by_name["behind"]["part"]) == ("behind", "minor")
    assert by_name["behind"]["pr"] == {"state": "open", "number": 7, "url": "https://example.invalid/7", "to": "1.1.0"}
    assert by_name["current"]["state"] == "current"
    assert by_name["current"]["settings_error"]
    assert by_name["current"]["pr"] == {"state": "none"}
    assert by_name["ahead"]["state"] == "unknown"
    assert by_name["ahead"]["pr"]["state"] == "unknown"
    assert body["packages"] == [
        {"name": "fleet-helpers", "latest": None, "error": None, "repos": 0},  # known, pinned by nothing here
        {"name": "fleet-ratchets", "latest": "1.1.0", "error": None, "repos": 3}]


def test_a_checkout_behind_origin_is_listed_at_origins_pin(tmp_path, monkeypatch):
    """Origin already on the latest release is ``stale``, never ``behind``; short of it, behind from its pin."""
    isolate_git(tmp_path, monkeypatch)
    repo = make_repo(tmp_path, tmp_path / "unused-source")
    other = tmp_path / "other-clone"
    git(tmp_path, "clone", "-q", str(tmp_path / "origins" / "sample-app.git"), str(other))
    monkeypatch.setattr(listing_mod, "released_versions", lambda *a: ["1.0.0", "1.0.1", "1.1.0"])
    for there, state in (("1.0.1", "behind"), ("1.1.0", "stale")):
        (other / "requirements.txt").write_text(PIN.format(v=there) + "\n", encoding="utf-8")
        git(other, "commit", "-q", "-am", there)
        git(other, "push", "-q", "origin", "main")
        git(repo, "fetch", "-q", "origin")
        row = _listing(tmp_path / "projects", _github())["repos"][0]
        assert (row["pinned"], row["local_pinned"], row["state"]) == (there, "1.0.0", state)


def test_a_bump_pr_at_or_below_the_pin_is_superseded_and_not_shown(tmp_path, monkeypatch):
    monkeypatch.setattr(listing_mod, "released_versions", lambda *a: ["1.0.0", "1.1.0", "2.0.0"])
    for name, pin in (("past", "2.0.0"), ("level", "1.1.0"), ("below", "1.0.0")):
        _repo(tmp_path, name, pin)
    body = _listing(tmp_path, _github(prs=[_pr("past"), _pr("level"), _pr("below")]))
    assert {r["name"]: r["pr"]["state"] for r in body["repos"]} == {"past": "none", "level": "none", "below": "open"}


def test_an_unreadable_source_says_why_and_leaves_no_row_current(tmp_path, monkeypatch):
    def refuse(*_args):
        raise SourceError("the package source did not answer in time")

    monkeypatch.setattr(listing_mod, "released_versions", refuse)
    _repo(tmp_path, "one", "1.1.0")
    body = _listing(tmp_path, _github())
    assert body["packages"][1]["error"] == "the package source did not answer in time"
    assert [r["state"] for r in body["repos"]] == ["unknown"]


@pytest.mark.parametrize("github", [
    {"fetched_at": None},
    {"error": "gh failed"},
    {"fetched_at": (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()},
    {"prs": [_pr("other")] * 50},
])
def test_a_cache_that_cannot_prove_absence_never_says_no_pr(tmp_path, monkeypatch, github):
    monkeypatch.setattr(listing_mod, "released_versions", lambda *a: ["1.1.0"])
    _repo(tmp_path, "one", "1.0.0")
    assert _listing(tmp_path, _github(**github))["repos"][0]["pr"]["state"] == "unknown"


def test_the_route_answers_from_the_projects_folder_and_the_board_cache(webapp_client, tmp_path, monkeypatch):
    client, app, _overrides = webapp_client
    monkeypatch.setattr(listing_mod, "released_versions", lambda *a: ["1.1.0"])
    projects = tmp_path / "projects"
    _repo(projects, "one", "1.0.0")
    monkeypatch.setattr(app.state.webapp_config, "projects_dir", str(projects))

    body = client.get("/api/package-sync").json()

    assert [(r["name"], r["state"], r["pr"]["state"]) for r in body["repos"]] == [("one", "behind", "unknown")]

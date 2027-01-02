"""A merged runtime bump going live: what is behind, what is done about it, and what is said when it fails."""

from __future__ import annotations

from pathlib import Path

import pytest

from src import restart_check
from src.package_sync import golive, journal, live, preflight
from src.package_sync.move import Context
from src.package_sync.repos import pinned_repos
from src.scanner import ProjectDir
from tests._git_helper import git
from tests._package_sync_repos import isolate_git

OLD, NEW = "1.4.0", "1.5.0"
PIN = ("fleet-helpers @ https://example.invalid/releases/download/helpers-v{v}/"
       "fleet_helpers-{v}-py3-none-any.whl\n")


def _commit(repo: Path, version: str) -> None:
    (repo / "requirements.txt").write_text(PIN.format(v=version), encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", f"pin {version}")


def _install(repo: Path, version: str) -> None:
    site = repo / ".venv" / "Lib" / "site-packages"
    for old in site.glob("fleet_helpers-*.dist-info"):
        old.rmdir()
    (site / f"fleet_helpers-{version}.dist-info").mkdir(parents=True)


@pytest.fixture()
def behind(tmp_path, monkeypatch):
    """A clone one merged bump behind its origin, with the old release installed."""
    isolate_git(tmp_path, monkeypatch)
    upstream = tmp_path / "upstream"
    upstream.mkdir()
    git(upstream, "init", "-q", "-b", "main")
    (upstream / ".gitignore").write_text(".venv/\n", encoding="utf-8")
    (upstream / ".fleet.toml").write_text("port = 8999\n", encoding="utf-8")
    (upstream / "tray.bat").write_text("@echo off\n", encoding="utf-8")
    _commit(upstream, OLD)
    repo = tmp_path / "sample-app"
    git(tmp_path, "clone", "-q", str(upstream), str(repo))
    _commit(upstream, NEW)
    git(repo, "fetch", "-q")
    _install(repo, OLD)
    monkeypatch.setattr(golive, "released_versions", lambda *a: [OLD, NEW])
    monkeypatch.setattr(golive, "install_requirements", lambda row, ctx: _install(row.path, NEW))
    monkeypatch.setattr(golive.sys, "platform", "win32")
    return repo


def _row(repo: Path):
    return pinned_repos([ProjectDir("sample-app", "sample-app", repo)])[0]


def _ctx(tmp_path: Path, sessions=()) -> Context:
    return Context(sessions=lambda: list(sessions), processes=lambda: [], journal_file=tmp_path / "journal.jsonl")


def _served(monkeypatch, repo: Path) -> None:
    sha = git(repo, "rev-parse", "HEAD").strip()
    monkeypatch.setattr(golive.live, "listening_ports", lambda: {8999})
    monkeypatch.setattr(golive.live, "app_of",
                        lambda row, ports, processes: live.App("served", 8999, "/api/version", sha))


def _sweep(tmp_path, repo, monkeypatch, restart, sessions=()):
    _served(monkeypatch, repo)
    alerts = []
    done = golive.sweep([_row(repo)], _ctx(tmp_path, sessions), tmp_path, None,
                        alert=lambda cfg, bump, reason: alerts.append(bump), restart=restart)
    return done, alerts


def test_a_merged_bump_is_pulled_installed_and_restarted(tmp_path, behind, monkeypatch):
    restarted = []

    def restart(root, port, path, env):
        restarted.append((root, port))
        return golive.Outcome(golive.DONE, "restarted")

    done, alerts = _sweep(tmp_path, behind, monkeypatch, restart)

    assert [o.outcome for o in done] == [golive.DONE]
    assert restarted == [(behind, 8999)] and not alerts
    assert NEW in (behind / "requirements.txt").read_text(encoding="utf-8")
    assert live.installed_release(_row(behind))[0] == NEW


def test_a_restart_that_serves_the_old_commit_alerts_once_naming_the_bump(tmp_path, behind, monkeypatch):
    def restart(*_):
        return golive.Outcome(golive.FAILED, "the restart did not bring up the new commit", alert=True)

    _, alerts = _sweep(tmp_path, behind, monkeypatch, restart)
    # Still behind (the app's pid never changed), and not tried again for the same pin.
    _install(behind, OLD)
    again, more = _sweep(tmp_path, behind, monkeypatch, restart)

    assert alerts == [f"sample-app: fleet-helpers {OLD} \u2192 {NEW}"]
    assert again == [] and more == []
    assert journal.read(tmp_path / "journal.jsonl")[-1]["outcome"] == golive.FAILED


def test_a_proven_restart_is_never_repeated_for_the_same_pin(tmp_path, behind, monkeypatch):
    restarts = []

    def restart(*_):
        restarts.append(1)
        return golive.Outcome(golive.DONE, "restarted")

    _sweep(tmp_path, behind, monkeypatch, restart)
    # The app still reads as behind (here: it names no commit that pins the new release).
    monkeypatch.setattr(golive.live, "assess",
                        lambda row, pin, app: live.Live(live.BEHIND, pin, installed=pin))
    golive.sweep([_row(behind)], _ctx(tmp_path), tmp_path, None, restart=restart)

    assert restarts == [1]


def test_a_session_mid_turn_leaves_the_checkout_alone_and_says_why(tmp_path, behind, monkeypatch):
    session = {"project_dir": str(behind), "turn_status": "working", "alive": True}

    done, _ = _sweep(tmp_path, behind, monkeypatch, None, sessions=[session])

    assert done[0].outcome == golive.SKIPPED and "mid-turn" in done[0].reason
    assert OLD in (behind / "requirements.txt").read_text(encoding="utf-8")


def test_a_restart_that_needs_confirmation_is_left_to_the_owner(tmp_path, behind, monkeypatch):
    (behind / ".fleet.toml").write_text("port = 8999\n[helpers_update]\nrestart_confirm = true\n", encoding="utf-8")

    done, _ = _sweep(tmp_path, behind, monkeypatch, None)

    assert done[0].outcome == golive.MANUAL
    assert live.installed_release(_row(behind))[0] == OLD


@pytest.mark.parametrize("app, state", [
    (live.App("unknown", why="the listening ports could not be read"), live.UNKNOWN),
    (live.App("served", 8999, "/api/version", "0000000"), live.UNKNOWN),
    (live.App("none"), live.LIVE),
])
def test_an_unread_app_is_never_live(behind, app, state):
    _install(behind, NEW)
    git(behind, "merge", "-q", "--ff-only", "origin/main")

    assert live.assess(_row(behind), NEW, app).state == state


def test_an_app_serving_the_commit_before_the_bump_is_behind(behind):
    old_sha = git(behind, "rev-parse", "HEAD").strip()
    git(behind, "merge", "-q", "--ff-only", "origin/main")
    _install(behind, NEW)

    state = live.assess(_row(behind), NEW, live.App("served", 8999, "/api/version", old_sha))

    assert state.state == live.BEHIND and OLD in state.why


@pytest.mark.parametrize("code, outcome, alert", [
    (restart_check.EXIT_OK, golive.DONE, False),
    (restart_check.EXIT_FAILED, golive.FAILED, True),
    (restart_check.EXIT_NOT_CONFIRMED, golive.UNKNOWN, True),
])
def test_only_a_proven_restart_passes(tmp_path, monkeypatch, code, outcome, alert):
    monkeypatch.setattr(golive.restart_check, "restart", lambda *a, **k: code)

    out = golive.restart_app(tmp_path, 8999, "/api/version", {})

    assert (out.outcome, out.alert) == (outcome, alert)


@pytest.mark.parametrize("age, state", [(60, live.LIVE), (-60, live.BEHIND), (None, live.UNKNOWN)])
def test_only_a_python_process_older_than_the_install_keeps_a_portless_repo_from_live(behind, age, state):
    (behind / ".fleet.toml").unlink()
    _install(behind, NEW)
    installed_at = live.installed_release(_row(behind))[1]
    started = 0.0 if age is None else installed_at + age
    process = preflight.ProcessRow(41, "python.exe", str(behind), "", started)

    app = live.app_of(_row(behind), set(), lambda: [process])

    assert live.assess(_row(behind), NEW, app).state == state


def test_a_script_that_ended_during_the_install_leaves_no_restart_to_the_owner(tmp_path, behind, monkeypatch):
    # The earlier read saw a process; by the time the release is in, none is listed.
    monkeypatch.setattr(golive.live, "listening_ports", lambda: set())
    app = live.App("unknown", why="a Python process runs from it", since=1.0)

    assert golive.go_live(_row(behind), NEW, _ctx(tmp_path), app).outcome == golive.DONE

"""Package sync against sandbox repos: each failure case ends as the issue states, with its reason.

The install into a ``.venv`` is faked (the pin names an invented wheel URL); git, the gate,
the branch, the merge and the push all run for real on throwaway repos.
"""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import List

import pytest

from src.installer import venv_python
from src.package_sync import journal, pins, preflight, turns, waits
from src.package_sync import move as move_mod
from src.package_sync import restart as restart_mod
from src.package_sync.move import Context, failing_stage, move
from src.package_sync.run import run_all
from src.progress.run_tracker import RunProgress
from tests._git_helper import GIT_HEAVY, git
from tests._package_sync_repos import (
    PIN,
    PKG,
    add_helpers,
    gate_line,
    gate_script,
    isolate_git,
    make_repo,
    make_source,
    row_of,
)

pytestmark = GIT_HEAVY
VERSIONS = ["1.0.0", "1.0.1", "1.1.0", "2.0.0"]


@pytest.fixture(autouse=True)
def _own_git(tmp_path, monkeypatch):
    isolate_git(tmp_path, monkeypatch)


@pytest.fixture
def installs(monkeypatch) -> List[str]:
    calls: List[str] = []

    def fake(row, spec, ctx):
        calls.append(spec)
        return "no matching distribution" if "9.9.9" in spec else ""

    monkeypatch.setattr(move_mod, "_install", fake)
    return calls


def _ctx(tmp_path: Path, sessions=None, processes=lambda: []) -> Context:
    return Context(sessions=lambda: [] if sessions is None else sessions, processes=processes,
                   journal_file=tmp_path / "journal.jsonl", log_dir=tmp_path / "logs")


def _pin_on(repo: Path, ref: str) -> str:
    return pins.pinned(PKG, git(repo, "show", f"{ref}:requirements.txt"))


def test_a_pin_moves_in_its_tag_and_its_wheel_name():
    text = "a\n" + PIN.format(v="1.0.0") + "\nb\n"
    moved = pins.repin(PKG, text, "1.2.3")
    assert moved == "a\n" + PIN.format(v="1.2.3") + "\nb\n"
    assert pins.pinned(PKG, moved) == "1.2.3" and pins.pinned(PKG, "fleet-ratchets==1.0.0\n") is None
    assert [pins.bump_kind("1.0.0", v) for v in ("1.0.1", "1.1.0", "2.0.0")] == ["patch", "minor", "major"]
    assert pins.bump_kind("1.1.0", "1.0.0") == "minor"


def test_released_versions_come_from_the_tags_oldest_first(tmp_path):
    src = make_source(tmp_path, ("1.10.0", "1.2.0", "1.9.1"))
    git(src, "tag", "unrelated-v3.0.0")
    assert pins.released_versions(PKG, str(src), tmp_path) == ["1.2.0", "1.9.1", "1.10.0"]
    # The reason is git's own error line, not the tail of its advice that follows it.
    with pytest.raises(pins.SourceError, match="could not be read: fatal: "):
        pins.released_versions(PKG, str(tmp_path / "gone"), tmp_path)


def test_a_passing_move_merges_and_leaves_no_branch(tmp_path, installs):
    repo = make_repo(tmp_path, make_source(tmp_path), name="merges")
    res = move(row_of(repo), "1.0.1", VERSIONS, _ctx(tmp_path))
    assert (res.outcome, res.kind) == ("merged", "patch"), res.reason
    assert _pin_on(repo, "main") == "1.0.1" and _pin_on(tmp_path / "origins" / "merges.git", "main") == "1.0.1"
    assert git(repo, "branch", "--show-current") == "main" and not git(repo, "branch", "--list", "package-sync/*")


def test_a_move_says_each_phase_as_it_starts(tmp_path, installs):
    said: List[str] = []
    ctx = _ctx(tmp_path)
    ctx.say = said.append
    res = move(row_of(make_repo(tmp_path, make_source(tmp_path))), "1.0.1", VERSIONS, ctx)
    assert res.outcome == "merged", res.reason
    assert said == ["cutting the branch", "installing fleet-ratchets 1.0.1",
                    "running its gate (the [ratchets_update] gate)", "merging"]


def test_a_repeated_step_keeps_when_it_began_and_a_new_one_restarts_it():
    progress = RunProgress()
    progress.begin(1)
    progress.started("a", "waiting")
    first = progress.snapshot()["step_at"]
    progress.started("a", "waiting")
    assert progress.snapshot()["step_at"] == first
    progress.started("a", "merging")
    assert progress.snapshot()["step_at"] > first
    progress.finish()
    assert not {"step", "step_at"} & set(progress.snapshot())


def test_a_passing_release_with_no_changelog_entry_stays_on_its_branch(tmp_path, installs):
    repo = make_repo(tmp_path, make_source(tmp_path, entries=("1.0.0",)))
    result = move(row_of(repo), "1.1.0", ["1.0.0", "1.1.0"], _ctx(tmp_path))
    assert result.outcome == "open" and "the release has no changelog entry" in result.reason
    assert _pin_on(repo, "main") == "1.0.0" and _pin_on(repo, result.branch) == "1.1.0"


def test_a_changelog_entry_that_cannot_be_read_is_unknown_and_merges_nothing(tmp_path, installs):
    repo = make_repo(tmp_path, make_source(tmp_path, ("1.0.0",)))  # 1.1.0 has no tag to fetch
    result = move(row_of(repo), "1.1.0", ["1.0.0", "1.1.0"], _ctx(tmp_path))
    assert result.outcome == "unknown" and "could not be read" in result.reason and result.next_step
    assert _pin_on(repo, "main") == "1.0.0" and _pin_on(repo, result.branch) == "1.1.0"


def test_a_failed_move_puts_the_venv_back(tmp_path, installs):
    repo = make_repo(tmp_path, make_source(tmp_path), gate=gate_line(1))
    res = move(row_of(repo), "1.0.1", VERSIONS, _ctx(tmp_path))
    assert res.outcome == "failed" and _pin_on(repo, res.branch) == "1.0.1"
    assert "ratchets-v1.0.0" in installs[-1], "the .venv goes back to the base's pin"


def test_a_dirty_or_off_branch_checkout_is_skipped(tmp_path, installs):
    src = make_source(tmp_path)
    dirty = make_repo(tmp_path, src, name="dirty")
    (dirty / "scratch.txt").write_text("x", encoding="utf-8")
    off = make_repo(tmp_path, src, name="off")
    git(off, "checkout", "-q", "-b", "feature")
    for repo, words in ((dirty, "uncommitted"), (off, "on feature, not main")):
        res = move(row_of(repo), "1.0.1", VERSIONS, _ctx(tmp_path))
        assert res.outcome == "skipped" and words in res.reason
    assert installs == []


def test_an_idle_session_is_no_reason_to_skip_the_repo(tmp_path, installs):
    repo = make_repo(tmp_path, make_source(tmp_path))
    idle = [{"project_dir": str(repo), "turn_status": state} for state in sorted(preflight.IDLE_STATES)]
    res = move(row_of(repo), "1.0.1", VERSIONS, _ctx(tmp_path, sessions=idle))
    assert res.outcome == "merged" and _pin_on(repo, "main") == "1.0.1"


@pytest.mark.parametrize("state, words", [
    ("working", "mid-turn"), ("awaiting-decision", "mid-turn"), ("waiting-on-task", "mid-turn"),
    ("unknown", "could not be read"), (None, "could not be read"),
])
def test_a_session_not_known_to_be_idle_skips_the_repo(tmp_path, installs, state, words):
    repo = make_repo(tmp_path, make_source(tmp_path))
    live = [{"project_dir": str(repo / "sub"), "turn_status": state}]
    res = move(row_of(repo), "1.0.1", VERSIONS, _ctx(tmp_path, sessions=live))
    assert res.outcome == "skipped" and words in res.reason
    assert installs == []


def test_an_unlisted_roster_skips_the_repo(tmp_path, installs):
    repo = make_repo(tmp_path, make_source(tmp_path))
    ctx = _ctx(tmp_path)
    ctx.sessions = lambda: None
    res = move(row_of(repo), "1.0.1", VERSIONS, ctx)
    assert res.outcome == "skipped" and "could not be listed" in res.reason


def test_a_session_that_goes_mid_turn_during_the_gate_keeps_the_merge_waiting(tmp_path, installs):
    repo = make_repo(tmp_path, make_source(tmp_path))
    rosters = iter([[], [{"project_dir": str(repo), "turn_status": "working"}]])
    ctx = _ctx(tmp_path)
    ctx.sessions = lambda: next(rosters)
    res = move(row_of(repo), "1.0.1", VERSIONS, ctx)
    assert res.outcome == "open" and "mid-turn" in res.reason and _pin_on(repo, "main") == "1.0.0"


def test_a_checkout_moved_during_the_gate_is_never_merged(tmp_path, installs):
    commit = 'gate = ["git", "commit", "--allow-empty", "-q", "-m", "someone else"]'
    repo = make_repo(tmp_path, make_source(tmp_path), gate=commit)
    res = move(row_of(repo), "1.0.1", VERSIONS, _ctx(tmp_path))
    assert res.outcome == "unknown" and "changed while" in res.reason and _pin_on(repo, "main") == "1.0.0"
    assert git(repo, "branch", "--list", res.branch)


def _served(repo: Path, name: str = "python.exe") -> preflight.ProcessRow:
    return preflight.ProcessRow(41, name, "", str(repo / ".venv" / "Scripts" / name))


def test_a_gate_only_package_moves_under_a_served_app_and_reads_no_processes(tmp_path, installs):
    repo = make_repo(tmp_path, make_source(tmp_path))

    def unread():
        raise AssertionError("a gate-only move looked at the processes")

    res = move(row_of(repo), "1.0.1", VERSIONS, _ctx(tmp_path, processes=unread))
    assert res.outcome == "merged" and res.restart == ""


def _helpers_move(tmp_path, rows, *, tray: bool = True, own: bool = False):
    src = make_source(tmp_path)
    repo = make_repo(tmp_path, src)
    add_helpers(repo, src, gate=gate_line(0))
    if tray:
        (repo / "tray.bat").write_text("@echo off\n", encoding="utf-8")
        git(repo, "add", "tray.bat")
        git(repo, "commit", "-q", "-m", "tray")
        git(repo, "push", "-q", "origin", "main")
    ctx = _ctx(tmp_path, processes=lambda: None if rows is None else [r(repo) for r in rows])
    ctx.own_root = repo if own else None
    return repo, move(row_of(repo, "fleet-helpers"), "1.0.1", ["1.0.0", "1.0.1"], ctx)


@pytest.mark.parametrize("platform", ["win32", "darwin"])
def test_a_merged_runtime_move_under_a_served_app_offers_a_restart(tmp_path, installs, platform, monkeypatch):
    monkeypatch.setattr(move_mod.sys, "platform", platform)

    def row(repo):
        if platform == "win32":
            return _served(repo)
        # a macOS framework Python re-runs from the framework: only its working folder names the checkout
        return preflight.ProcessRow(41, "Python", str(repo), "/Library/Frameworks/Python.framework/Python")

    _repo, res = _helpers_move(tmp_path, [row])
    assert res.outcome == "merged" and "on the old version" in res.reason
    assert res.restart == ("tray" if platform == "win32" else "manual")


@pytest.mark.parametrize("own, tray, offer", [(True, True, "self"), (False, False, "manual")])
def test_the_restart_offer_follows_whose_app_it_is(tmp_path, installs, own, tray, offer):
    _repo, res = _helpers_move(tmp_path, [_served], own=own, tray=tray)
    assert (res.outcome, res.restart) == ("merged", offer)


def test_nothing_but_a_python_process_asks_for_a_restart(tmp_path, installs):
    _repo, res = _helpers_move(tmp_path, [lambda repo: _served(repo, "copilot.exe")])
    assert (res.outcome, res.restart) == ("merged", "")


def test_unreadable_processes_skip_a_runtime_move(tmp_path, installs):
    _repo, res = _helpers_move(tmp_path, None)
    assert res.outcome == "skipped" and "could not be read" in res.reason


def test_a_runtime_package_with_no_gate_to_exercise_it_is_skipped(tmp_path, installs):
    src = make_source(tmp_path)
    repo = make_repo(tmp_path, src)
    add_helpers(repo, src)
    res = move(row_of(repo, "fleet-helpers"), "1.0.1", ["1.0.0", "1.0.1"], _ctx(tmp_path))
    assert res.outcome == "skipped" and "[helpers_update]" in res.reason


@pytest.mark.parametrize("install_exit", [1, 0])
def test_a_restart_installs_first_and_a_failed_install_refuses_it(tmp_path, installs, monkeypatch, install_exit):
    repo, _res = _helpers_move(tmp_path, [_served])
    python = venv_python(repo)
    python.parent.mkdir(parents=True)
    python.write_text("", encoding="utf-8")
    steps: List[str] = []

    def pip(argv, *args, **kwargs):
        steps.append("install " + argv[-1])
        return install_exit, "ERROR: no such wheel"

    monkeypatch.setattr(restart_mod, "run_command", pip)
    monkeypatch.setattr(restart_mod, "restart_tray_bat", lambda bat: steps.append("tray") or 0)
    row = row_of(repo, "fleet-helpers")
    if install_exit:
        with pytest.raises(restart_mod.RestartError, match="installing requirements.txt failed"):
            restart_mod.restart(row, "1.0.1", _ctx(tmp_path))
        assert steps == ["install requirements.txt"]
    else:
        restart_mod.restart(row, "1.0.1", _ctx(tmp_path))
        assert steps == ["install requirements.txt", "tray"]


def test_a_session_no_card_names_has_an_unknown_turn_state(tmp_path):
    live = [{"session_id": "a", "project_dir": str(tmp_path), "alive": True}]
    rows = turns.with_turn_status(live, tmp_path / "sessions.json")
    assert rows[0]["turn_status"] == "unknown"


def test_an_install_failure_fails_and_keeps_the_branch(tmp_path, installs):
    repo = make_repo(tmp_path, make_source(tmp_path, ("1.0.0", "9.9.9")))
    res = move(row_of(repo), "9.9.9", ["1.0.0", "9.9.9"], _ctx(tmp_path))
    assert res.outcome == "failed" and "install failed" in res.reason and "is kept" in res.reason
    assert git(repo, "branch", "--list", res.branch)


def test_a_failing_gate_names_its_stage(tmp_path, installs):
    gate = gate_line(1, out="security ratchet: FAIL (security baseline)")
    repo = make_repo(tmp_path, make_source(tmp_path), gate=gate)
    res = move(row_of(repo), "1.0.1", VERSIONS, _ctx(tmp_path))
    assert res.outcome == "failed" and res.stage == "security ratchet: FAIL (security baseline)"
    assert _pin_on(repo, "main") == "1.0.0" and (tmp_path / "logs").is_dir()
    assert failing_stage("ok\nGATE-RESULT: FAIL\nstage x: FAILED\n") == "stage x: FAILED"
    # A ratchet that cannot run (exit 2) says CONFIG ERROR, never FAIL.
    assert failing_stage(">> docs ratchet\ndocs ratchet: CONFIG ERROR: x\n") == "docs ratchet: CONFIG ERROR: x"


@pytest.mark.parametrize("gate, timeout, cause, step", [
    (gate_line(3, out="docs ratchet: NOT CONFIRMED: git could not start"), 120,
     "docs ratchet: NOT CONFIRMED: git could not start", "sample-app-fleet-ratchets-1.0.1-retry.log"),
    (gate_line(0, sleep=30), 1, "timed out after 1 s", "press Update again"),
])
def test_an_unknown_gate_runs_twice_then_says_its_cause_and_next_step(tmp_path, installs, gate, timeout, cause, step):
    repo = make_repo(tmp_path, make_source(tmp_path), gate=gate, timeout=timeout)
    ctx, said = _ctx(tmp_path), []
    ctx.quiet, ctx.say = lambda: "", said.append
    res = move(row_of(repo), "1.0.1", VERSIONS, ctx)
    assert res.outcome == "unknown" and _pin_on(repo, "main") == "1.0.0"
    assert res.cause == cause and cause in res.reason and "run twice" in res.reason and step in res.next_step
    assert said[-2:] == ["running its gate once more", "putting its .venv back"]
    prompt = res.to_dict()["fix_prompt"]
    for words in ("sample-app", "fleet-ratchets 1.0.0 to 1.0.1", res.branch, cause, res.next_step):
        assert words in prompt


@pytest.mark.parametrize("steps, outcome, runs", [
    ([(3, ""), (0, "")], "merged", 2),
    ([(3, ""), (1, "docs ratchet: FAIL")], "failed", 2),
    ([(1, "docs ratchet: FAIL"), (0, "")], "failed", 1),  # a failed gate is an answer: never asked again
])
def test_only_an_unknown_gate_is_run_again(tmp_path, installs, steps, outcome, runs):
    repo = make_repo(tmp_path, make_source(tmp_path), gate=gate_script(tmp_path, *steps))
    ctx = _ctx(tmp_path)
    ctx.quiet = lambda: ""
    res = move(row_of(repo), "1.0.1", VERSIONS, ctx)
    assert (res.outcome, len((tmp_path / "runs").read_text())) == (outcome, runs), res.reason


@pytest.mark.parametrize("refusal", ["the computer stayed busy", "mid-turn", "the checkout changed"])
def test_an_unknown_gate_is_left_alone_where_a_second_run_is_not_safe(tmp_path, installs, refusal):
    repo = make_repo(tmp_path, make_source(tmp_path), gate=gate_script(tmp_path, (3, "")))
    ctx, live = _ctx(tmp_path), []
    ctx.sessions = lambda: live

    def quiet() -> str:
        if refusal == "mid-turn":
            live.append({"project_dir": str(repo), "turn_status": "working"})
        elif refusal == "the checkout changed":
            git(repo, "commit", "--allow-empty", "-q", "-m", "someone else")
        return refusal if "computer" in refusal else ""

    ctx.quiet = quiet
    res = move(row_of(repo), "1.0.1", VERSIONS, ctx)
    assert res.outcome == "unknown" and refusal in res.reason and (tmp_path / "runs").read_text() == "x"


def test_a_retry_takes_each_repo_as_its_session_ends_and_gives_up_on_one_that_stays_busy(tmp_path):
    src = make_source(tmp_path)
    items = [(row_of(make_repo(tmp_path, src, name=n)), None) for n in ("a-busy", "b-ends", "c-idle")]
    states = {"a-busy": "working", "b-ends": "working", "c-idle": "awaiting-input"}
    slept = []

    def sleep(seconds):
        slept.append(seconds)
        states["b-ends"] = "awaiting-input"

    def roster():
        return [{"project_dir": str(i[0].path), "turn_status": states[i[0].name]} for i in items]

    order = [i[0].name for i in waits.as_they_go_idle(items, roster, lambda item: None, sleep)]
    assert order == ["c-idle", "b-ends", "a-busy"]
    assert sum(slept) == waits.IDLE_POLL_S + waits.IDLE_WAIT_S


def test_an_unread_load_is_not_a_quiet_computer():
    levels = iter(["danger", "normal"])
    assert waits.until_quiet(lambda: next(levels), lambda s: None) == ""
    assert "stayed busy" in waits.until_quiet(lambda: "attention", lambda s: None)
    assert "could not be read" in waits.until_quiet(lambda: "unknown", lambda s: None)


def _origin_moves_on(tmp_path: Path, pin: str = "") -> None:
    """Another checkout pushes to ``origin``: an unrelated file, or the pin moved to ``pin``."""
    other = tmp_path / "other-clone"
    git(tmp_path, "clone", "-q", str(tmp_path / "origins" / "sample-app.git"), str(other))
    if pin:
        (other / "requirements.txt").write_text("requests>=2\n" + PIN.format(v=pin) + "\n", encoding="utf-8")
    else:
        (other / "x.txt").write_text("moved on", encoding="utf-8")
    git(other, "add", "-A")
    git(other, "commit", "-q", "-m", "elsewhere")
    git(other, "push", "-q", "origin", "main")


def test_a_refused_push_leaves_the_move_open(tmp_path, installs):
    repo = make_repo(tmp_path, make_source(tmp_path))
    hook = tmp_path / "origins" / "sample-app.git" / "hooks" / "pre-receive"
    hook.write_text("#!/bin/sh\necho blocked >&2\nexit 1\n", encoding="utf-8", newline="\n")
    hook.chmod(0o755)
    res = move(row_of(repo), "1.0.1", VERSIONS, _ctx(tmp_path))
    assert res.outcome == "open" and "refused" in res.reason and _pin_on(repo, "main") == "1.0.0"


def test_a_base_only_behind_origin_is_fast_forwarded_and_the_move_merges(tmp_path, installs):
    repo = make_repo(tmp_path, make_source(tmp_path))
    _origin_moves_on(tmp_path)
    res = move(row_of(repo), "1.0.1", VERSIONS, _ctx(tmp_path))
    assert res.outcome == "merged", res.reason
    assert (repo / "x.txt").is_file() and _pin_on(repo, "origin/main") == "1.0.1"
    assert git(repo, "rev-parse", "main") == git(repo, "rev-parse", "origin/main")


@pytest.mark.parametrize("there", ["1.0.1", "1.1.0"])
def test_a_target_origin_already_has_is_current_and_cuts_no_branch(tmp_path, installs, there):
    repo = make_repo(tmp_path, make_source(tmp_path))
    _origin_moves_on(tmp_path, there)
    before = git(repo, "rev-parse", "main")
    res = move(row_of(repo), "1.0.1", VERSIONS, _ctx(tmp_path))
    assert res.outcome == "current" and res.reason == f"already on {there} at origin; the local main is behind"
    assert git(repo, "rev-parse", "main") == before and installs == []
    assert git(repo, "branch", "--list", "package-sync/*") == "" and not res.branch


def test_a_diverged_base_is_skipped_and_nothing_is_cut(tmp_path, installs):
    repo = make_repo(tmp_path, make_source(tmp_path))
    _origin_moves_on(tmp_path)
    (repo / "mine.txt").write_text("local work", encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "mine")
    res = move(row_of(repo), "1.0.1", VERSIONS, _ctx(tmp_path))
    assert res.outcome == "skipped" and "behind origin" in res.reason and "fast-forwarded" in res.reason
    assert git(repo, "branch", "--list", "package-sync/*") == "" and installs == []


def test_an_origin_that_cannot_be_fetched_skips_the_repo_as_unknown(tmp_path, installs):
    repo = make_repo(tmp_path, make_source(tmp_path))
    git(repo, "remote", "set-url", "origin", str(tmp_path / "gone.git"))
    res = move(row_of(repo), "1.0.1", VERSIONS, _ctx(tmp_path))
    assert res.outcome == "skipped" and "could not be fetched" in res.reason and "unknown" in res.reason
    assert installs == []


def test_a_refused_commit_leaves_the_checkout_as_it_was(tmp_path, installs, monkeypatch):
    """A commit hook or a missing git identity refuses the pin commit: nothing may stay behind, on an old git too."""
    real = move_mod.run_git_proc

    def no_restore(repo, args, **kwargs):
        if args[0] == "restore":  # git older than 2.23 has no such command
            return subprocess.CompletedProcess(args, 1, "", "git: 'restore' is not a git command.")
        return real(repo, args, **kwargs)

    monkeypatch.setattr(move_mod, "run_git_proc", no_restore)
    repo = make_repo(tmp_path, make_source(tmp_path))
    hook = repo / ".git" / "hooks" / "pre-commit"
    hook.write_text("#!/bin/sh\necho blocked >&2\nexit 1\n", encoding="utf-8", newline="\n")
    hook.chmod(0o755)
    res = move(row_of(repo), "1.0.1", VERSIONS, _ctx(tmp_path))
    assert res.outcome == "failed" and "commit the pin" in res.reason and "nothing was changed" in res.reason
    assert git(repo, "status", "--porcelain") == "" and row_of(repo).pinned == "1.0.0"
    assert git(repo, "branch", "--list", "package-sync/*") == "" and not res.branch and installs == []


def test_a_version_the_source_lacks_fails_and_a_current_pin_is_current(tmp_path, installs):
    repo = make_repo(tmp_path, make_source(tmp_path))
    assert move(row_of(repo), "3.0.0", VERSIONS, _ctx(tmp_path)).outcome == "failed"
    assert move(row_of(repo), "1.0.0", VERSIONS, _ctx(tmp_path)).outcome == "current"


def test_unreadable_settings_skip_the_repo_before_anything_moves(tmp_path, installs):
    repo = make_repo(tmp_path, make_source(tmp_path))
    row = row_of(repo)
    (repo / ".fleet.toml").write_text("[ratchets_update\n", encoding="utf-8")
    res = move(row_of(repo), "1.0.1", VERSIONS, _ctx(tmp_path))
    assert row.settings.error == "" and res.outcome == "skipped" and ".fleet.toml could not be read" in res.reason
    assert installs == [] and git(repo, "branch", "--list", "package-sync/*") == ""


def test_a_source_that_stops_answering_stops_the_run_and_reports_it_partial(tmp_path, installs, monkeypatch):
    src = make_source(tmp_path, ("1.0.0", "1.0.1"))
    first = row_of(make_repo(tmp_path, src, name="a-first"))
    second = row_of(make_repo(tmp_path, src, name="b-second"))
    calls = {"n": 0}
    real = pins.released_versions

    def drops(package, source, cwd):
        calls["n"] += 1
        if calls["n"] > 1:
            raise pins.SourceError("the package source did not answer in time")
        return real(package, source, cwd)

    monkeypatch.setattr("src.package_sync.run.released_versions", drops)
    progress = RunProgress()
    progress.begin(2)
    out = run_all([(first, None), (second, None)], _ctx(tmp_path), progress, tmp_path)
    assert [r["outcome"] for r in out] == ["merged", "unknown"] and out[1]["reason"].startswith("not run")
    snap = progress.snapshot()
    assert snap["finished_at"] and snap["done"] == 2 and "stopped" in snap["error"]
    lines = journal.read(tmp_path / "journal.jsonl")
    assert [(e["repo"], e["outcome"]) for e in lines] == [("a-first", "merged"), ("b-second", "unknown")]
    assert journal.revert_target(lines, "a-first", PKG.name, "1.0.1") == "1.0.0"
    assert journal.revert_target(lines, "a-first", PKG.name, "1.0.0") is None


def test_one_dead_source_does_not_stop_the_repos_of_another(tmp_path, installs):
    """A repo pinned to a source this computer cannot reach must not hold back the rest."""
    src = make_source(tmp_path, ("1.0.0", "1.0.1"))
    first = row_of(make_repo(tmp_path, tmp_path / "unreachable-source", name="a-first"))
    second = row_of(make_repo(tmp_path, src, name="b-second"))
    progress = RunProgress()
    progress.begin(2)
    out = run_all([(first, None), (second, None)], _ctx(tmp_path), progress, tmp_path)
    assert [r["outcome"] for r in out] == ["unknown", "merged"] and out[0]["reason"].startswith("not run")
    assert not progress.snapshot()["error"], "the run went on, so it did not stop early"

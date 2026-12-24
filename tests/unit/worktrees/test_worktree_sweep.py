"""The worktree sweep: what it removes, lists, keeps and refuses.

fleet-config is stood in for (its own suite covers the classes and the safe
remover), so no test can scan or remove a real worktree. ``facts`` runs against
a throwaway repository.
"""

from __future__ import annotations

import logging
import re
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.webapp import worktree_sweep
from src.subprocess_flags import NO_WINDOW
from src.worktrees.contract import SweepContract, SweepUnavailable
from src.worktrees.facts import Facts, read_facts
from src.worktrees.service import Refused, Settings, WorktreeSweep

SETTINGS = Settings("fleet-config", "projects", "octo")
_FACTS = Facts(branch="feat/x", files=2, unpushed=1, ahead=1, mark="m1")


def _finding(root: Path, name: str, cls: str, evidence: str = "") -> SimpleNamespace:
    (root / name).mkdir()
    (root / name / ".git").write_text("gitdir: elsewhere")
    return SimpleNamespace(name=name, path=root / name, cls=cls, evidence=evidence, outcome="")


class _Contract:
    sweep = SimpleNamespace(FINISHED="finished", HAS_WORK="has-work", UNKNOWN="unknown")

    def __init__(self, findings: list) -> None:
        self.findings, self.removed, self.held = findings, [], None

    def scan(self, root, cards):
        return self.findings

    def remove_finished(self, findings):
        done = [f for f in findings if f.cls == "finished"]
        for f in done:
            self.remove(f.path)
            f.outcome = "REMOVED"
        return done

    def holder(self, path, cards):
        return self.held

    refusal = ""

    def remove(self, path):
        return self.remove_reasoned(path)[0]

    def remove_reasoned(self, path):
        if self.refusal:
            return 2, self.refusal
        self.removed.append(path.name)
        (path / ".git").unlink()
        path.rmdir()
        return 0, ""

    def removable(self, name):
        return "-wt-" in name

    def parse_name(self, name):
        repo, _, number = name.rpartition("-wt-")
        return (repo, int(number)) if repo else (None, None)


@pytest.fixture
def rig(tmp_path):
    contract = _Contract([
        _finding(tmp_path, "demo-wt-1", "finished"),
        _finding(tmp_path, "demo-wt-2", "has-work"),
        _finding(tmp_path, "demo-wt-3", "unknown", "PR state not established"),
        _finding(tmp_path, "demo-wt-4", "in-use"),
    ])
    facts = {"now": _FACTS}

    def build() -> WorktreeSweep:
        return WorktreeSweep(
            load=lambda _dir: contract, facts=lambda _path: facts["now"],
            issue_state=lambda *_: ("closed", "2026-11-21T10:00:00Z"),
            keeps_file=tmp_path / "keeps.json",
        )

    return SimpleNamespace(contract=contract, facts=facts, build=build, sweep=build())


def _row(sweep: WorktreeSweep, name: str) -> dict:
    return next(r for r in sweep.section()["items"] if r["name"] == name)


def test_a_pass_removes_only_finished_and_lists_the_rest(rig, caplog):
    assert rig.sweep.section()["state"] == "unread"
    rig.sweep.run_pass(SETTINGS, lambda: [], apply=False)
    assert rig.contract.removed == []

    with caplog.at_level(logging.INFO):
        rig.sweep.run_pass(SETTINGS, lambda: [], apply=True)
    assert rig.contract.removed == ["demo-wt-1"]
    assert "removed demo-wt-1" in caplog.text
    section = rig.sweep.section()
    assert section["state"] == "ok"
    assert [(r["name"], r["state"]) for r in section["items"]] == [
        ("demo-wt-2", "has-work"), ("demo-wt-3", "unknown")]
    work, unknown = section["items"]
    assert (work["repo"], work["number"], work["files"], work["issue"]) == ("demo", 2, 2, "closed")
    assert unknown["why"] == "PR state not established"


@pytest.mark.parametrize("error,state", [(SweepUnavailable("no sweep"), "unavailable"), (OSError(), "unknown")])
def test_a_pass_that_cannot_run_is_never_zero_leftovers(rig, error, state):
    def broken(_dir):
        raise error

    sweep = WorktreeSweep(load=broken, keeps_file=Path("unused"))
    sweep.run_pass(SETTINGS, lambda: [], apply=True)
    assert sweep.section()["state"] == state
    assert sweep.section()["reason"]


def test_any_sibling_worktree_name_can_be_removed(tmp_path):
    """The safe helper takes ``<repo>-wt-<anything>``, not only an issue number."""
    contract = SweepContract(SimpleNamespace(
        WORKTREE_RE=re.compile(r"^(?P<repo>.+)-wt-(?P<number>\d+)$"), WT_SEP="-wt-",
        HAS_WORK="has-work", UNKNOWN="unknown",
    ), None, None)
    findings = [_finding(tmp_path, n, "has-work") for n in ("demo-wt-revendor-abc", "scratch")]
    contract.scan = lambda root, cards: findings
    sweep = WorktreeSweep(
        load=lambda _dir: contract, facts=lambda _path: _FACTS, keeps_file=tmp_path / "keeps.json")
    sweep.run_pass(SETTINGS, lambda: [], apply=False)
    assert [(r["name"], r["can_remove"]) for r in sweep.section()["items"]] == [
        ("demo-wt-revendor-abc", True), ("scratch", False)]


def test_a_missing_fleet_config_is_unavailable(tmp_path):
    for folder in ("", str(tmp_path)):
        with pytest.raises(SweepUnavailable):
            SweepContract.load(folder)


def test_keep_survives_a_restart_until_the_tree_changes(rig):
    rig.sweep.run_pass(SETTINGS, lambda: [], apply=False)
    wid = _row(rig.sweep, "demo-wt-2")["id"]
    with pytest.raises(Refused):
        rig.sweep.keep(wid, "stale")
    rig.sweep.keep(wid, "m1")
    # demo-wt-3 shares the fake mark but was not kept.
    assert [r["name"] for r in rig.sweep.section()["items"]] == ["demo-wt-3"]

    restarted = rig.build()
    restarted.run_pass(SETTINGS, lambda: [], apply=False)
    assert restarted.section()["kept"] == 1
    rig.facts["now"] = Facts(branch="feat/x", files=3, unpushed=1, ahead=1, mark="m2")
    restarted.run_pass(SETTINGS, lambda: [], apply=False)
    assert restarted.section()["kept"] == 0


def test_remove_refuses_a_changed_or_held_tree_then_uses_the_helper(rig):
    rig.sweep.run_pass(SETTINGS, lambda: [], apply=False)
    wid = _row(rig.sweep, "demo-wt-2")["id"]
    with pytest.raises(Refused, match="changed"):
        rig.sweep.remove(wid, "stale", SETTINGS, lambda: [])
    rig.contract.held = "In use: a live session"
    with pytest.raises(Refused, match="live session"):
        rig.sweep.remove(wid, "m1", SETTINGS, lambda: [])
    assert rig.contract.removed == []

    rig.contract.held = None
    rig.sweep.remove(wid, "m1", SETTINGS, lambda: [])
    assert rig.contract.removed == ["demo-wt-2"]
    assert "demo-wt-2" not in [r["name"] for r in rig.sweep.section()["items"]]


def test_a_refusal_shows_the_helpers_reason_not_its_exit_code(rig):
    rig.sweep.run_pass(SETTINGS, lambda: [], apply=False)
    wid = _row(rig.sweep, "demo-wt-2")["id"]
    rig.contract.refusal = "it holds 1 ignored path(s) nothing regenerates: out.csv"
    with pytest.raises(Refused) as caught:
        rig.sweep.remove(wid, "m1", SETTINGS, lambda: [])
    assert str(caught.value) == "Kept: it holds 1 ignored path(s) nothing regenerates: out.csv"
    assert "exit" not in str(caught.value)


def test_the_real_helper_refusal_is_read_from_what_it_prints(tmp_path):
    claim = SimpleNamespace(
        remove_worktree=lambda path: (
            print(
                f"REFUSING: {path} -- it holds 2 ignored path(s) nothing regenerates: a, b. "
                "Save them first. Nothing was touched.",
                file=sys.stderr,
            )
            or 2
        )
    )
    contract = SweepContract(None, claim, None)
    assert contract.remove_reasoned(tmp_path) == (
        2, "it holds 2 ignored path(s) nothing regenerates: a, b. Save them first.")
    silent = SweepContract(None, SimpleNamespace(remove_worktree=lambda path: 2), None)
    assert silent.remove_reasoned(tmp_path) == (2, "")


def test_remove_runs_as_a_background_job_and_a_double_tap_starts_one(rig):
    rig.sweep.run_pass(SETTINGS, lambda: [], apply=False)
    wid = _row(rig.sweep, "demo-wt-2")["id"]
    queued = []
    submit = lambda fn, *args: queued.append((fn, args))  # noqa: E731 — held, not run, until the test says
    assert rig.sweep.start_removal(wid, "m1", SETTINGS, lambda: [], submit) is True
    assert rig.sweep.start_removal(wid, "m1", SETTINGS, lambda: [], submit) is False
    assert len(queued) == 1 and rig.contract.removed == []
    assert rig.sweep.section()["removals"][wid]["outcome"] == "removing"

    fn, args = queued[0]
    fn(*args)
    section = rig.sweep.section()
    assert rig.contract.removed == ["demo-wt-2"]
    assert (
        section["removals"] == {}
        and section["last_removal"]["message"] == "Removed demo-wt-2."
    )


def test_a_refused_job_keeps_its_reason_on_the_row_and_can_be_tried_again(rig):
    rig.sweep.run_pass(SETTINGS, lambda: [], apply=False)
    wid = _row(rig.sweep, "demo-wt-2")["id"]
    rig.contract.refusal = "1 commit not merged anywhere"
    queued = []
    submit = lambda fn, *args: queued.append((fn, args))  # noqa: E731
    rig.sweep.start_removal(wid, "m1", SETTINGS, lambda: [], submit)
    queued[0][0](*queued[0][1])
    assert rig.sweep.section()["removals"][wid] == {
        "outcome": "kept", "message": "Kept: 1 commit not merged anywhere"}
    assert _row(rig.sweep, "demo-wt-2")  # still listed
    assert rig.sweep.start_removal(wid, "m1", SETTINGS, lambda: [], submit) is True


def test_holder_never_clears_what_it_cannot_establish(monkeypatch):
    verdicts = {}
    sweep = SimpleNamespace(
        IN_USE="in-use",
        UNKNOWN="unknown",
        classify_worktree=lambda path, **lk: verdicts[
            "marked" if lk["markers"] else "bare"
        ],
    )
    contract = SweepContract(sweep, None, None)
    lookups = {"dirs": [], "markers": {"demo#2": {}}, "processes": [], "managed": {}}
    monkeypatch.setattr(contract, "_lookups", lambda cards: dict(lookups))

    def holder(marked: str, bare: str):
        verdicts["marked"] = SimpleNamespace(cls=marked, evidence="e")
        verdicts["bare"] = SimpleNamespace(cls=bare, evidence="e")
        return contract.holder(Path("tree"), [])

    assert holder("has-work", "has-work") is None
    assert holder("unknown", "unknown") is None  # unknown content, nothing holding it
    assert "In use" in holder("unknown", "in-use")
    assert "Can't tell" in holder(
        "unknown", "has-work"
    )  # the marker's owner is unproven
    lookups["processes"] = None
    assert "Can't tell" in holder("has-work", "has-work")


def test_lane_watch_applies_on_start_lane_end_and_issue_close():
    watch = worktree_sweep.LaneWatch()
    assert watch.observe(None, set(), 0) is False
    assert watch.observe({"a", "b"}, set(), 30) is True  # webapp start
    assert watch.observe({"a", "b"}, set(), 60) is False
    assert watch.observe(None, set(), 90) is False  # unread ends no lane
    assert watch.observe({"a"}, set(), 120) is True
    assert watch.observe({"a"}, set(), 120 + worktree_sweep.FOLLOW_UP_SECONDS) is True
    assert watch.observe({"a"}, {("demo", 2)}, 2000) is True
    assert watch.observe({"a"}, {("demo", 2)}, 2030) is False


def test_an_unarmed_instance_never_sweeps():
    runner = worktree_sweep.SweepRunner(WorktreeSweep(load=pytest.fail))
    runner.request(object(), apply=True)
    assert runner.section() == {"state": "off"}


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-C", str(cwd), "-c", "user.name=t", "-c", "user.email=t@example.test",
         "-c", "core.hooksPath=no-hooks", "-c", "commit.gpgsign=false", *args],
        check=True, capture_output=True, timeout=60, creationflags=NO_WINDOW,
    )


def test_facts_count_the_work_and_move_with_it(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    (repo / "a.txt").write_text("one")
    _git(repo, "add", "a.txt")
    _git(repo, "commit", "-m", "first")
    (repo / "a.txt").write_text("two!")

    first = read_facts(repo)
    assert (first.branch, first.files, first.unpushed) == ("main", 1, 1)
    # A second edit of an already-changed file is still a change.
    (repo / "a.txt").write_text("three")
    assert read_facts(repo).mark != first.mark
    # No .git of its own: unread, never an empty tree.
    assert read_facts(tmp_path) == Facts()

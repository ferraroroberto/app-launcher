"""The read tools over the fleet's records: an issue, the owner checks, a
proof, the plan's groups and the design-review findings. What could not be read
is said as unknown, never as an empty list."""

from __future__ import annotations

import json

import pytest

from src.chief.planning.plan import read_chief_plan
from src.voice_connector.answers import VoiceToolError
from src.voice_connector.tooling import fleet_reads
from tests._voice_launcher import FakeLauncher

CHECK = {"ref": "demo-app#5", "repo": "demo-app", "number": 5, "title": "Toast", "kind": "validate-after",
         "block": True, "note": "complete", "reason": "shipped", "try": "Tap Save", "run": [], "expect": "A toast",
         "url": "u", "since": "2026-10-01", "proof": [], "unblocks": [], "mark": "later"}


def test_owner_checks_include_set_aside_ones_and_filter_by_repo():
    launcher = FakeLauncher()
    launcher.owner_items = [CHECK, {**CHECK, "ref": "other#1", "repo": "other", "number": 1, "mark": None,
                                    "unblocks": ["demo-app#9"]}, {**CHECK, "ref": "site#2", "repo": "site"}]
    answer = fleet_reads.list_owner_checks(launcher.get, "demo app")
    assert [c["ref"] for c in answer["owner_checks"]] == ["demo-app#5", "other#1"]
    assert answer["owner_checks"][0]["set_aside"] == "later"
    assert answer["owner_checks"][0]["expect"] == "A toast"


def test_an_issue_is_cut_and_counts_what_it_left_out():
    launcher = FakeLauncher()
    launcher.records["/api/board/issues/demo-app/7"] = {
        "repo": "demo-app", "number": 7, "title": "T", "state": "open", "body": "B",
        "comments": [{"author": "o", "created_at": str(n), "body": "x" * 2000} for n in range(12)],
        "comment_count": 40, "stages": [{"repo": "demo-app", "number": 8, "state": "closed"}], "stage_count": 1,
    }
    answer = fleet_reads.read_issue(launcher.get, "demo-app", "#7")
    assert len(answer["comments"]) == 10 and "cut here" in answer["comments"][0]["body"]
    assert answer["comments_left_out"].startswith("30 older")
    assert answer["stages"][0]["state"] == "closed"


@pytest.mark.parametrize("repo, number", [("", 1), ("demo-app", "soon"), ("demo-app", 0)])
def test_a_read_without_a_target_is_refused(repo, number):
    with pytest.raises(VoiceToolError, match="repo and the number"):
        fleet_reads.read_issue(FakeLauncher().get, repo, number)


def test_a_missing_proof_and_verdict_are_said():
    launcher = FakeLauncher()
    launcher.records["/api/board/proof/demo-app/3/detail"] = {
        "repo": "demo-app", "pr": 3, "issue": None,
        "verdict": {"state": "not judged", "reason": "no verdict is on file", "doubts": [], "criteria": []},
        "owner_notes": [], "comment_notes": "unknown", "owner_check": None, "proof": {"state": "no proof"},
    }
    answer, shots = fleet_reads.read_proof(launcher.get, "demo-app", 3)
    assert shots == [] and answer["summary"] == "demo-app PR 3: not judged; no proof"
    assert "comments could not be read" in answer["message"]


def _plan(launcher):
    launcher.chief_plan = {"state": "ok", "updated_at": "now", "lanes": [], "queue": [
        {"repo": "demo-app", "ref": "#1", "status": "queued", "title": "One"},
        {"repo": "demo-app", "ref": "#2", "status": "parked", "reason": "waits", "clears": "when #1 merges"},
    ], "history": [
        {"repo": "other", "ref": "#3", "status": "merged"},
    ]}


def test_plan_groups_follow_the_backlog_buckets():
    launcher = FakeLauncher()
    _plan(launcher)
    launcher.backlog = [{"repo": "demo-app", "number": 1, "bucket": "queued"},
                        {"repo": "demo-app", "number": 2, "bucket": "blocked"}]
    answer = fleet_reads.read_plan_groups(launcher.get)
    counts = {g["group"]: g["count"] for g in answer["groups"]}
    assert (counts["queued"], counts["blocked"], counts["closed"], counts["waiting"]) == (1, 1, 1, 0)
    blocked = next(g for g in answer["groups"] if g["group"] == "blocked")
    assert blocked["rows"][0]["reason"] == "waits" and blocked["rows"][0]["clears"] == "when #1 merges"
    assert "not_computed" not in answer


def test_an_unloaded_backlog_says_its_groups_are_unknown():
    launcher = FakeLauncher()
    _plan(launcher)
    answer = fleet_reads.read_plan_groups(launcher.get, "demo-app")
    assert [(g["group"], g["count"]) for g in answer["groups"]] == [("queue", 1), ("parked", 1)]
    assert "Blocked" in answer["not_computed"] and "unknown, not empty" in answer["message"]


def test_a_closed_rows_time_survives_the_plan_reader(tmp_path):
    path = tmp_path / "chief-plan.json"
    path.write_text(json.dumps({"version": 1, "history": [
        {"repo": "demo-app", "ref": "#3", "status": "merged", "closed_at": "2026-10-01T22:15:00Z"},
        {"repo": "demo-app", "ref": "#4", "status": "closed"},
    ]}), encoding="utf-8")
    launcher = FakeLauncher()
    launcher.chief_plan = read_chief_plan(path)
    answer = fleet_reads.read_plan_groups(launcher.get)
    timed, untimed = next(g for g in answer["groups"] if g["group"] == "closed")["rows"]
    assert timed["closed_at"] == "2026-10-01T22:15:00Z" and "closed_at" not in untimed


def test_unread_design_findings_are_unknown():
    launcher = FakeLauncher()
    launcher.records["/api/board/design-review"] = {"available": False, "repos": []}
    assert fleet_reads.list_design_findings(launcher.get)["repos"] == "unknown"
    launcher.records["/api/board/design-review"] = {"available": True, "repos": [
        {"repo": "demo-app", "findings": "unknown"}, {"repo": "site", "findings": []}]}
    assert "demo-app are unknown" in fleet_reads.list_design_findings(launcher.get)["message"]
    assert [r["repo"] for r in fleet_reads.list_design_findings(launcher.get, "site")["repos"]] == ["site"]

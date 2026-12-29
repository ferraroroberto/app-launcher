"""A voice read of a cold Board starts the refresh and waits a bounded time
for it; a refresh still running answers "loading", never unknown. A fake clock
and a fake launcher stand in for real time and for GitHub."""

from __future__ import annotations

import pytest

from src.voice_connector import board_load
from src.voice_connector.tooling import fleet_reads, sessions
from tests._voice_launcher import FakeLauncher

CHECK = {"ref": "demo-app#5", "repo": "demo-app", "number": 5, "title": "Toast", "kind": "validate-after",
         "block": True, "note": "n", "reason": "r", "try": "t", "run": [], "expect": "e",
         "url": "u", "since": "2026-10-01", "proof": [], "unblocks": [], "mark": None}


def _cold(reads: int = 2) -> FakeLauncher:
    launcher = FakeLauncher()
    launcher.cold, launcher.cold_reads = True, reads
    launcher.owner_items = [CHECK]
    return launcher


def test_a_cold_cache_starts_the_refresh_and_answers_from_fresh_data(clock):
    launcher = _cold()
    answer = fleet_reads.list_owner_checks(launcher.get)
    assert [c["ref"] for c in answer["owner_checks"]] == ["demo-app#5"]
    assert launcher.refresh_starts == 1
    assert all(params.get("view") for path, params in launcher.calls if path == "/api/board")


def test_a_refresh_still_running_at_the_bound_says_loading(clock):
    launcher = _cold(reads=10_000)
    answer = fleet_reads.list_owner_checks(launcher.get)
    assert answer["owner_checks"] == "loading" and "Ask again" in answer["message"]
    assert clock[0] == pytest.approx(board_load.WAIT_SECONDS, abs=board_load.POLL_SECONDS)


def test_a_failed_refresh_names_its_error_and_is_not_loading(clock):
    launcher = _cold()
    launcher.refresh_error = "rate limited"
    answer = fleet_reads.list_owner_checks(launcher.get)
    assert answer["owner_checks"] == "unknown" and "rate limited" in answer["message"]


def test_a_warm_cache_answers_at_once_without_waiting(clock):
    launcher = FakeLauncher()
    launcher.owner_items = [CHECK]
    assert fleet_reads.list_owner_checks(launcher.get)["count"] == 1
    assert clock[0] == 0 and launcher.refresh_starts == 0


def test_the_plan_groups_and_pending_prompts_wait_too(clock):
    launcher = _cold()
    launcher.chief_plan = {"state": "ok", "updated_at": "now", "lanes": [], "queue": []}
    assert "Ask again" not in fleet_reads.read_plan_groups(launcher.get)["message"]
    assert launcher.refresh_starts == 1
    stalled = _cold(reads=10_000)
    stalled.chief_plan = launcher.chief_plan
    assert "Ask again" in fleet_reads.read_plan_groups(stalled.get)["message"]
    cold = _cold()
    assert len(sessions.list_pending_prompts(cold.get)["owner_checks"]) == 1
    stuck = _cold(reads=10_000)
    assert sessions.list_pending_prompts(stuck.get)["owner_checks"] == "loading"

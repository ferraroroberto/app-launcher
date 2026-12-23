"""A PC with no fleet-config has none of the hook-state files; every reader says unknown, never empty."""

from __future__ import annotations

from pathlib import Path

import pytest

from src import board, perf_ledger
from src.chief.hook_state import NEEDS_FLEET_CONFIG, missing_note
from src.chief.planning import plan as chief_plan
from src.supervisor import DOWN, UNKNOWN, parts
from tests.unit.board._support import NOW


@pytest.fixture
def no_fleet_config(tmp_path: Path) -> Path:
    """A state folder that does not exist, as on a PC that never had fleet-config."""
    return tmp_path / "no-such-hooks" / "state"


def test_missing_note_names_a_missing_folder_and_a_missing_file(tmp_path: Path) -> None:
    assert missing_note(tmp_path / "gone" / "x.json") == NEEDS_FLEET_CONFIG
    assert missing_note(tmp_path / "x.json") == NEEDS_FLEET_CONFIG
    # A folder with no plan yet is a real answer once fleet-config is there.
    assert missing_note(tmp_path / "x.json", folder_only=True) is None


def test_a_file_that_exists_but_is_corrupt_gets_no_note(tmp_path: Path) -> None:
    target = tmp_path / "sessions-state.json"
    target.write_text("{not json", encoding="utf-8")
    assert "note" not in board.read_sessions_state(target, now=NOW)
    assert "note" not in board.read_rate_limits(target, now=NOW)


def test_board_readers_say_unavailable_with_the_note(no_fleet_config: Path) -> None:
    for read in (board.read_sessions_state, board.read_active_issues, board.read_rate_limits):
        result = read(no_fleet_config / "f.json", now=NOW)
        assert result["available"] is False and result["note"] == NEEDS_FLEET_CONFIG, read.__name__


def test_chief_plan_is_unknown_not_empty_without_the_folder(no_fleet_config: Path) -> None:
    result = chief_plan.read_chief_plan(no_fleet_config / "chief-plan.json")
    assert result == {"state": "unknown", "note": NEEDS_FLEET_CONFIG}
    index = chief_plan.read_plan_index(no_fleet_config / "chief-plan.json")
    assert index["state"] == "unknown" and index["queue"] == [] and index["lanes"] == []


def test_chief_plan_with_no_file_in_a_present_folder_stays_empty(tmp_path: Path) -> None:
    assert chief_plan.read_chief_plan(tmp_path / "chief-plan.json") == {"state": "empty"}
    assert chief_plan.read_plan_index(tmp_path / "chief-plan.json")["state"] == "ok"


def test_perf_ledger_report_carries_the_note_only_when_missing(tmp_path: Path, no_fleet_config: Path) -> None:
    missing = perf_ledger.build_report(no_fleet_config / "ledger.jsonl")
    assert missing == {"ledger": "missing", "apps": {}, "note": NEEDS_FLEET_CONFIG}
    present = tmp_path / "ledger.jsonl"
    present.write_text("", encoding="utf-8")
    assert "note" not in perf_ledger.build_report(present)


def test_hook_relay_probe_is_unknown_without_the_folder_and_down_with_it(
    no_fleet_config: Path, tmp_path: Path,
) -> None:
    unknown = parts.probe_hook_relay(str(no_fleet_config / "sessions-state.json"), lambda: [], now=1.0)
    assert unknown.state == UNKNOWN and unknown.reason == NEEDS_FLEET_CONFIG
    # Fleet-config's folder is there but the relay never wrote the file: that is a real break.
    down = parts.probe_hook_relay(str(tmp_path / "sessions-state.json"), lambda: [], now=1.0)
    assert down.state == DOWN

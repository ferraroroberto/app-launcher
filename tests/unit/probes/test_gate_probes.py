"""The Gates card's reader: which markers are gates, their state, and each platform's process rows."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Optional

import pytest

from src.monitoring import gates

from ._platforms import PLATFORM_IDS, PLATFORMS, Machine, Proc

_STARTED = "2026-01-02T10:00:00Z"
_NOW = gates._epoch(_STARTED) + 300  # type: ignore[operator]
# The runner script as each platform's process table spells it.
_RUNNER = {
    "win32": r"X:\fleet\scripts\ci\remote_gate.py",
    "darwin": "/fleet/scripts/ci/remote_gate.py",
    "linux": "/fleet/scripts/ci/remote_gate.py",
}


def _marker(state: Path, pid: int, checkout: Path, label: str = "gate", **keys: object) -> None:
    folder = state / "gate-inflight"
    folder.mkdir(parents=True, exist_ok=True)
    body = {"pid": pid, "repo": str(checkout), "label": label, "started": _STARTED, **keys}
    (folder / f"{pid}.json").write_text(json.dumps(body), encoding="utf-8")


def _slot(state: Path, name: str) -> None:
    folder = state / "gate-slots"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / name).write_text(json.dumps({"started": _STARTED}), encoding="utf-8")


def _read(state: Path, dead: tuple = (), hosts: Optional[dict] = None) -> dict:
    return gates.read(state, now=_NOW, alive=lambda pid, _: pid not in dead, host_of=(hosts or {}).get)


@pytest.mark.parametrize("platform", PLATFORMS, ids=PLATFORM_IDS)
def test_a_reused_pid_and_a_gone_one_are_not_alive(monkeypatch, platform):
    machine = Machine(platform, Proc(10, create_time_=1000.0), Proc(11, denied=frozenset({"create_time"})))
    monkeypatch.setattr(gates, "psutil", machine)
    assert gates.process_alive(10, 1500.0) is True
    assert gates.process_alive(10, 500.0) is False  # created after the marker: another process
    assert gates.process_alive(99, 1500.0) is False
    assert gates.process_alive(11, 1500.0) is None


@pytest.mark.parametrize("platform", PLATFORMS, ids=PLATFORM_IDS)
def test_the_gate_host_is_read_off_the_runner_child(monkeypatch, platform):
    runner = [platform.python_exe, _RUNNER[platform.sys_platform], "--host", "mac", "--repo-dir", "repo"]
    machine = Machine(
        platform, Proc(10), Proc(20, ppid_=10, cmdline_=runner),
        Proc(30), Proc(31, ppid_=30, denied=frozenset({"cmdline"})),
    )
    monkeypatch.setattr(gates, "psutil", machine)
    assert gates.gate_host(10) == "mac"
    assert gates.gate_host(30) is None
    assert gates.gate_host(99) is None


def test_slot_ticket_and_host_give_each_gate_its_state(tmp_path: Path):
    state = tmp_path / "state"
    _marker(state, 1, tmp_path / "alpha-wt-7")
    _marker(state, 2, tmp_path / "beta")
    _marker(state, 3, tmp_path / "gamma", label="release")
    _marker(state, 4, tmp_path / "delta")
    _marker(state, 5, tmp_path / "gone")
    _marker(state, 6, tmp_path / "epsilon", phase="cheap")
    _slot(state, "gate.1.abc.json")
    _slot(state, "gate.2.def.json")
    _slot(state, "wait.gate.2.123.def.json")  # a queued gate can leave a slot marker behind
    body = _read(state, dead=(5,), hosts={3: "mac"})
    assert body["state"] == "ok"
    rows = {g["repo"]: (g["issue"], g["status"], g["where"]) for g in body["gates"]}
    assert rows == {
        "alpha": (7, "running", "local"),
        "beta": (None, "waiting", "local"),
        "gamma": (None, "running", "mac"),
        "delta": (None, "unknown", "unknown"),
        "epsilon": (None, "starting", "local"),
    }
    assert {g["history"] for g in body["gates"]} == {"none"}


def test_unreadable_files_are_unknown_never_no_gate(tmp_path: Path):
    state = tmp_path / "state"
    assert _read(state) == {"state": "ok", "gates": []}  # never gated: no folder yet
    (state / "gate-inflight").mkdir(parents=True)
    (state / "gate-inflight" / "8.json").write_text("{not json", encoding="utf-8")
    assert _read(state) == {"state": "unknown", "gates": []}
    assert _read(state, dead=(8,)) == {"state": "ok", "gates": []}
    (state / "gate-inflight" / "8.json").unlink()
    (state / "gate-slots").write_text("a file, so the folder cannot be listed", encoding="utf-8")
    _marker(state, 9, tmp_path / "alpha")
    body = _read(state)
    assert body["state"] == "unknown"
    assert [g["status"] for g in body["gates"]] == ["unknown"]


_STAGE = {"stage": "security", "stage_index": 3, "stage_total": 5, "stage_started": _STARTED}


@pytest.mark.parametrize("keys, stage", [
    (_STAGE, {"name": "security", "index": 3, "total": 5}),
    ({}, None),
    ({"stage": "security"}, "unknown"),
    ({**_STAGE, "stage": " "}, "unknown"),
    ({**_STAGE, "stage_index": 6}, "unknown"),
    ({**_STAGE, "stage_index": True}, "unknown"),
    ({**_STAGE, "stage_total": "5"}, "unknown"),
    ({**_STAGE, "stage_started": "soon"}, "unknown"),
])
def test_a_running_gates_stage_is_whole_or_unknown(tmp_path: Path, keys, stage):
    _marker(tmp_path, 1, tmp_path / "alpha", **keys)
    _slot(tmp_path, "gate.1.abc.json")
    assert [g["stage"] for g in _read(tmp_path)["gates"]] == [stage]


def test_rows_read_running_then_starting_then_waiting_this_pc_first():
    ordered = [  # (status, where, elapsed)
        ("running", "local", 90), ("running", "local", 10), ("running", "mac", 500),
        ("starting", "local", 600), ("waiting", "local", 700), ("waiting", "mac", 800),
        ("unknown", "unknown", 900),
    ]
    rows = [{"status": s, "where": w, "elapsed_seconds": e} for s, w, e in ordered]
    assert sorted(reversed(rows), key=gates._order) == rows


def test_any_worktree_suffix_names_its_repo_and_only_digits_an_issue():
    assert gates.split_checkout("x/alpha-wt-7") == ("alpha", 7)
    assert gates.split_checkout("x/alpha-wt-ps1475") == ("alpha", None)


def test_the_typical_run_is_the_repos_median_passing_gate_across_its_worktrees(tmp_path: Path):
    state = tmp_path / "state"
    state.mkdir()
    primary, lane = tmp_path / "alpha", tmp_path / "alpha-wt-4"

    def run(tree: Path, seconds: int, code: int = 0, label: str = "gate") -> str:
        return json.dumps({"kind": "gate", "label": label, "exit": code, "seconds": seconds,
                           "checkout_key": gates.checkout_key(tree)})

    events = [run(primary, 100), run(lane, 300), run(lane, 200), run(lane, 5, code=1),
              run(lane, 9000, label="release"), run(tmp_path / "beta", 9000)]
    (state / "lane-events.jsonl").write_text("\n".join(events), encoding="utf-8")
    (state / "lane-log.jsonl").write_text(json.dumps({"repo": "alpha", "issue": 4}), encoding="utf-8")
    assert gates.typical_seconds(state, str(primary), "gate") == (200, True)
    assert gates.typical_seconds(state, str(tmp_path / "alpha-wt-ps9"), "gate") == (200, True)
    assert gates.typical_seconds(state, str(tmp_path / "gamma"), "gate") == (None, True)

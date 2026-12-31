"""Unit tests for :mod:`src.monitoring.lane_load`.

A session's CPU reading must be unknown (absent) whenever it cannot be
established, never zero; and ``hot`` must hold between its two thresholds.
"""

from __future__ import annotations

from typing import Any, Dict, List

import psutil
import pytest

from src.monitoring import lane_load

HUB = "http://127.0.0.1:8000"


class _Proc:
    def __init__(self, pid: int, name: str, sid: str) -> None:
        self.pid, self._sid = pid, sid
        self.info = {"name": name, "create_time": 1.0}

    def environ(self) -> Dict[str, str]:
        if self._sid == "denied":
            raise psutil.AccessDenied(self.pid)
        return {lane_load.SESSION_ENV: self._sid} if self._sid else {}


def _lane(key: str, percent: float, memory: float = 3000.0) -> Dict[str, Any]:
    return {"key": key, "cpu_percent": percent, "cores": 16, "memory_mb": memory}


@pytest.fixture
def hub(monkeypatch: pytest.MonkeyPatch) -> Dict[str, Any]:
    """A fake process table and hub; tests set ``lanes`` and ``at``."""
    lane_load.reset()
    state: Dict[str, Any] = {"lanes": [], "at": 100.0, "state": "ok"}
    procs: List[_Proc] = [
        _Proc(11, "claude.exe", "alpha"), _Proc(22, "claude.exe", "beta"),
        _Proc(33, "claude.exe", "denied"), _Proc(44, "python.exe", "gamma"),
    ]
    monkeypatch.setattr(lane_load.psutil, "process_iter", lambda attrs: iter(procs))
    monkeypatch.setattr(lane_load.hub_lanes, "lanes", lambda base: {
        "state": state["state"], "sampled_at": state["at"], "lanes": state["lanes"]})
    yield state
    lane_load.reset()


def _read(hub: Dict[str, Any], percent: float, now: float) -> Dict[str, Any]:
    hub["lanes"] = [_lane("repo@11-1", percent)]
    hub["at"] = now
    return lane_load.readings(HUB, [("alpha", "")], now=now)["alpha"]


def test_a_lane_is_matched_by_agent_pid_then_by_issue(hub: Dict[str, Any]) -> None:
    hub["lanes"] = [_lane("repo@11-1700000000", 25.0), _lane("Repo#7", 50.0)]
    got = lane_load.readings(HUB, [("alpha", ""), ("beta", "repo#7"), ("gamma", "repo#7")], now=0.0)
    assert got["alpha"] == {"percent": 25, "hot": False, "cores_used": 4.0, "cores": 16, "memory_mb": 3000}
    assert got["beta"]["percent"] == 50
    assert "gamma" not in got, "a session with no agent process here has no reading"


def test_hot_turns_on_above_25_and_off_only_below_20(hub: Dict[str, Any]) -> None:
    # 20 s apart: past the smoothing window, inside the history's lifetime.
    seen = [_read(hub, percent, at)["hot"] for at, percent in
            ((0, 25.0), (20, 26.0), (40, 22.0), (60, 19.0), (80, 24.0))]
    assert seen == [False, True, True, False, False]


def test_the_figure_is_the_mean_of_the_last_ten_seconds(hub: Dict[str, Any]) -> None:
    assert [_read(hub, p, at)["percent"] for at, p in ((0, 10.0), (5, 40.0), (15, 40.0))] == [10, 25, 40]


@pytest.mark.parametrize("case", ["hub unknown", "hub elsewhere", "hub off", "lane not listed"])
def test_no_reading_is_absent_never_zero(hub: Dict[str, Any], case: str) -> None:
    hub["lanes"] = [_lane("repo@11-1", 30.0)]
    base = HUB
    if case == "hub unknown":
        hub["state"] = "unknown"
    elif case == "hub elsewhere":
        base = "http://192.168.1.20:8000"
    elif case == "hub off":
        base = ""
    else:
        hub["lanes"] = [_lane("repo@99-1", 30.0)]
    assert lane_load.readings(base, [("alpha", "")], now=0.0) == {}


def test_processes_are_only_this_sessions_lane_busiest_first(
    hub: Dict[str, Any], monkeypatch: pytest.MonkeyPatch,
) -> None:
    def proc(pid: int, root: Any, cpu: float) -> Dict[str, Any]:
        lane = None if root is None else {"session_pid": root}
        return {"pid": pid, "name": "x", "entry": None, "cpu_percent": cpu, "memory_mb": 1.0,
                "owner": {"lane": lane}}

    monkeypatch.setattr(lane_load.hub_lanes, "processes", lambda base: {
        "state": "ok", "processes": [proc(1, 11, 1.0), proc(2, 22, 9.0), proc(3, 11, 5.0), proc(4, None, 3.0)]})
    got = lane_load.processes(HUB, "alpha")
    assert [p["pid"] for p in got["processes"]] == [3, 1]
    assert lane_load.processes(HUB, "gamma") == {"state": "unknown", "processes": None}


_OWNERS = {"lane": 20.0, "job": 1.0, "app": 30.0, "other": 2.0, "unknown": 0.5, "unseen": 6.5, "idle": 40.0}


@pytest.mark.parametrize("missing", [None, "idle", "unseen", "machine"])
def test_the_machine_split_is_the_hubs_totals_or_wholly_unknown(
    monkeypatch: pytest.MonkeyPatch, missing: str
) -> None:
    lane_load.reset()
    owners = {k: {"cpu_percent": v} for k, v in _OWNERS.items() if k != missing}
    body = {"state": "ok", "sampled_at": 1.0, "lanes": [], "owners": owners,
            "machine": None if missing == "machine" else {"cpu_percent": 60.0}}
    monkeypatch.setattr(lane_load.hub_lanes, "lanes", lambda base: body)
    got = lane_load.machine(HUB, now=0.0)
    lane_load.reset()
    if missing:
        assert got == {"state": "unknown", "percent": None, "owners": None}
    else:
        assert got["state"] == "ok" and got["percent"] == 60
        assert [(o["id"], o["percent"]) for o in got["owners"]] == [
            ("lane", 20.0), ("job", 1.0), ("app", 30.0), ("other", 9.0), ("idle", 40.0)]

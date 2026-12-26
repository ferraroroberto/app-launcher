"""The gate host Test runs the runner's smoke test and never reads unknown as a pass (#3476)."""

from __future__ import annotations

import pytest

from src.chief import gate_smoke


def _runner(tmp_path, body: str) -> str:
    """A projects folder holding a fake runner; returns its path."""
    path = tmp_path / gate_smoke._RUNNER
    path.parent.mkdir(parents=True)
    path.write_text(body, encoding="utf-8")
    return str(tmp_path)


@pytest.mark.parametrize("line, result, said", [
    ("REMOTE_GATE=pass reason=ok host=box tree=abc skipped=1 seconds=4", "passed", "1 test skipped"),
    ("REMOTE_GATE=unknown reason=busy host=box tree=abc skipped=unknown seconds=0 detail=held", "unknown", "busy"),
    ("REMOTE_GATE=fail reason=gate-failed host=box tree=abc skipped=0 seconds=2", "failed", "failed on the host"),
    ("nothing useful", "unknown", "no verdict"),
])
def test_the_runners_verdict_is_the_answer(tmp_path, line, result, said):
    projects = _runner(tmp_path, f"print({line!r})\n")
    answer = gate_smoke.check_gate_host("box.a", "user@example", projects)
    assert answer["result"] == result
    assert said in answer["detail"]


def test_a_run_past_the_timeout_is_killed_and_unknown(tmp_path, monkeypatch):
    monkeypatch.setattr(gate_smoke, "RUN_TIMEOUT_S", 1)
    projects = _runner(tmp_path, "import time\ntime.sleep(60)\n")
    answer = gate_smoke.check_gate_host("box", "user@example", projects)
    assert answer == {"result": "unknown", "detail": "smoke test gave no verdict within 1 seconds"}


def test_without_a_runner_the_ssh_check_runs_and_says_so(tmp_path, monkeypatch):
    monkeypatch.setattr(gate_smoke.gate_probe, "probe_gate_host",
                        lambda destination: {"result": "reachable", "detail": "git and python3 found"})
    answer = gate_smoke.check_gate_host("box", "user@example", str(tmp_path))
    assert answer["result"] == "reachable"
    assert "SSH check only" in answer["detail"]

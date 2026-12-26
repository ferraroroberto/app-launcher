"""The gate host Test action keeps reachable, unreachable and unknown apart (#3465)."""

from __future__ import annotations

import subprocess
from types import SimpleNamespace

import pytest

from src.chief import gate_probe


@pytest.mark.parametrize(("code", "stdout", "stderr", "result"), [
    (0, "GATE-PROBE=done\n", "", "reachable"),
    (0, "MISSING=git\nGATE-PROBE=done\n", "", "reachable"),
    (255, "", "user@example: Permission denied (publickey).", "unreachable"),
    (255, "", "connect to host example: Connection timed out", "unreachable"),
    (1, "", "", "unknown"),
    (0, "a login banner\n", "", "unknown"),
])
def test_each_ssh_outcome_has_its_own_answer(monkeypatch, code, stdout, stderr, result):
    monkeypatch.setattr(gate_probe.subprocess, "run", lambda *a, **k: SimpleNamespace(
        returncode=code, stdout=stdout, stderr=stderr))
    answer = gate_probe.probe_gate_host("user@example")
    assert answer["result"] == result
    assert "example" not in answer["detail"]


@pytest.mark.parametrize("error", [subprocess.TimeoutExpired("ssh", 1), FileNotFoundError()])
def test_no_answer_is_unknown(monkeypatch, error):
    def _raise(*_a, **_k):
        raise error

    monkeypatch.setattr(gate_probe.subprocess, "run", _raise)
    assert gate_probe.probe_gate_host("user@example")["result"] == "unknown"

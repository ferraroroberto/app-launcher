"""The evidence read when the webapp stops answering: real sockets and processes, a faked network."""

from __future__ import annotations

import os
import socket
from datetime import datetime
from types import SimpleNamespace

import pytest

from src.monitoring import failure_evidence, network_check, webapp_stderr
from src.monitoring.failure_evidence import CpuTrail, Target, capture


@pytest.fixture
def free_port():
    with socket.create_server(("127.0.0.1", 0)) as held:
        port = held.getsockname()[1]
    return port


def _target(port: int, **changes) -> Target:
    return Target(**{"host": "127.0.0.1", "port": port, "base_url": f"http://127.0.0.1:{port}", "pid": os.getpid(),
                     "exit_code": None, "session_host_port": port, **changes})


def test_a_bundle_holds_every_fact_and_no_secret(free_port, tmp_path, monkeypatch):
    monkeypatch.setattr(webapp_stderr, "LOG_PATH", tmp_path / "webapp-stderr.log")
    monkeypatch.setattr(network_check, "check", lambda _name: {"state": "up"})
    webapp_stderr.LOG_PATH.write_text(
        "".join(f"line {n} hush\n" for n in range(30)) + '  File "C:\\x\\slow.py", line 9 in read_all\n', encoding="utf-8")
    seen = capture(_target(free_port), since=datetime.now(), busy_for_s=600, redact=lambda t: t.replace("hush", "[R]"))
    assert seen["port"] == "refused" and seen["version"]["state"] == "no answer"
    assert seen["process"]["state"] == "alive" and seen["process"]["threads"] > 0 and seen["process"]["memory_mb"] > 0
    assert seen["machine"]["total_mb"] > seen["machine"]["free_mb"] > 0
    assert seen["session_host"] == {"state": "no answer", "why": "ConnectionError", "build": "unknown"}
    assert seen["log"] == [f"line {n} [R]" for n in range(10, 30)]
    shown = failure_evidence.lines(seen)
    assert "port: refused" in shown and "  line 29 [R]" in shown and "(busy for 10 min)" in shown[0]


def test_a_fact_that_cannot_be_read_is_unknown_and_costs_no_other(free_port, tmp_path, monkeypatch):
    def _refuse(*_a, **_kw):
        raise OSError("not today")

    monkeypatch.setattr(webapp_stderr, "LOG_PATH", tmp_path / "webapp-stderr.log")
    monkeypatch.setattr(failure_evidence, "_load", _refuse)
    monkeypatch.setattr(network_check, "check", _refuse)
    shown = failure_evidence.lines(capture(_target(free_port), since=datetime.now(), busy_for_s=0, redact=str))
    assert shown[0] == "PC: CPU unknown, memory free unknown of unknown"
    assert "port: refused" in shown
    assert any(line.startswith("network: unknown") for line in shown)


def test_the_cpu_trail_counts_from_the_first_busy_probe():
    readings = iter([(0, 100), (99, 200), (198, 300), (200, 400)])
    now = iter(range(0, 6000, 60))
    trail = CpuTrail(read=lambda: next(readings), clock=lambda: next(now))
    trail.note()
    assert trail.busy_for_s() == 0
    trail.note()
    trail.note()
    assert trail.busy_for_s() == 180
    trail.note()
    assert trail.busy_for_s() == 0


@pytest.mark.parametrize("adapters, gateway, dns, state", [
    (0, "no adapter", "no adapter", "down"),
    (1, "answers", "no answer", "up"),
    (1, "no answer", "answers", "up"),
    (1, "no answer", "no answer", "down"),
    (1, "unknown", "no answer", "unknown"),
    (None, "unknown", "unknown", "unknown"),
])
def test_the_network_is_down_only_when_every_check_says_so(adapters, gateway, dns, state):
    assert network_check.verdict(adapters, gateway, dns) == state


def test_the_check_names_a_vpn_and_a_proxy_without_their_addresses(monkeypatch):
    address = SimpleNamespace(family=socket.AF_INET, address="203.0.113.7")
    monkeypatch.setattr(network_check.psutil, "net_if_addrs", lambda: {"Corp VPN": [address], "Loopback": []})
    monkeypatch.setattr(network_check.psutil, "net_if_stats", lambda: {"Corp VPN": SimpleNamespace(isup=True)})
    monkeypatch.setattr(network_check.urllib.request, "getproxies", lambda: {"https": "http://proxy.example.com:3128"})
    monkeypatch.setattr(network_check, "_gateway", lambda: network_check.UNKNOWN)
    monkeypatch.setattr(network_check, "_dns", lambda _name: network_check.ANSWERS)
    assert network_check.check("host.example.com") == {
        "state": "up", "gateway": "unknown", "dns": "answers", "vpn": "up", "proxy": "set"}

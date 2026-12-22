"""The forced restart's evidence probes, fed each platform's shape of a process and a network."""

from __future__ import annotations

import contextlib
import socket
from types import SimpleNamespace

import pytest

from src.monitoring import failure_evidence, network_check

PLATFORMS = ["win32", "darwin", "linux"]


class _Process:
    """A psutil process: Windows counts handles, macOS and Linux count file descriptors."""

    def __init__(self, platform: str) -> None:
        setattr(self, "num_handles" if platform == "win32" else "num_fds", lambda: 7)

    def oneshot(self):
        return contextlib.nullcontext()

    def memory_info(self):
        return SimpleNamespace(rss=64 * 1024 * 1024)

    def num_threads(self) -> int:
        return 5


@pytest.mark.parametrize("platform", PLATFORMS)
def test_a_process_is_sized_on_every_platform(platform):
    assert failure_evidence._sizes([_Process(platform)] * 2) == {"memory_mb": 128, "threads": 10, "handles": 14}


@pytest.mark.parametrize("platform", PLATFORMS)
def test_only_windows_asks_the_gateway_and_no_other_reads_it_as_down(platform, monkeypatch):
    address = SimpleNamespace(family=socket.AF_INET, address="203.0.113.7")
    monkeypatch.setattr(network_check.sys, "platform", platform)
    monkeypatch.setattr(network_check, "_gateway_windows", lambda: network_check.NO_ANSWER)
    monkeypatch.setattr(network_check, "_dns", lambda _name: network_check.NO_ANSWER)
    monkeypatch.setattr(network_check.psutil, "net_if_addrs", lambda: {"en0": [address]})
    monkeypatch.setattr(network_check.psutil, "net_if_stats", lambda: {"en0": SimpleNamespace(isup=True)})
    seen = network_check.check("host.example.com")
    assert seen["state"] == ("down" if platform == "win32" else "unknown")

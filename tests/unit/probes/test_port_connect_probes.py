"""The loopback connect probes, against the code each platform returns for a refused connect."""

from __future__ import annotations

import socket
from types import SimpleNamespace

import pytest

from app.tray import registered_trays
from app.webapp import manager
from scripts import run_named_tunnel

from ._platforms import LINUX, MACOS, PLATFORM_IDS, WINDOWS

_PROBES = {
    "tray": (registered_trays, registered_trays.port_listening),
    "webapp": (
        manager,
        lambda port: manager.WebappManager(
            manager.WebappManagerConfig(host="0.0.0.0", port=port)
        ).is_port_in_use(),
    ),
    "tunnel": (run_named_tunnel, run_named_tunnel._have_listener),
}


def _fake_socket(monkeypatch, module, code: int) -> list:
    dialled: list = []

    class _Socket:
        def __init__(self, *_args) -> None:
            pass

        def __enter__(self):
            return self

        def __exit__(self, *_exc):
            return False

        def settimeout(self, _seconds: float) -> None:
            pass

        def connect_ex(self, address) -> int:
            dialled.append(address)
            return code

    monkeypatch.setattr(
        module,
        "socket",
        SimpleNamespace(socket=_Socket, AF_INET=socket.AF_INET, SOCK_STREAM=socket.SOCK_STREAM),
    )
    return dialled


@pytest.mark.parametrize("name", sorted(_PROBES))
@pytest.mark.parametrize("platform", (WINDOWS, MACOS, LINUX), ids=PLATFORM_IDS)
def test_only_a_zero_connect_counts_as_listening(monkeypatch, platform, name):
    module, probe = _PROBES[name]
    dialled = _fake_socket(monkeypatch, module, platform.refused_errno)
    assert probe(8445) is False
    _fake_socket(monkeypatch, module, 0)
    assert probe(8445) is True
    # A wildcard bind is dialled on loopback: macOS and Windows differ on connecting to 0.0.0.0.
    assert dialled == [("127.0.0.1", 8445)]

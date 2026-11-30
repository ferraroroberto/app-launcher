"""``diagnostics.listener_pids``: who holds a LISTEN socket, this process included."""

from __future__ import annotations

import os
import socket

from src import diagnostics
from src.ports_scan import Listener


def test_names_this_process_for_a_port_it_listens_on(scan_reason):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        sock.listen()
        port = sock.getsockname()[1]
        assert os.getpid() in (diagnostics.listener_pids(port) or []), scan_reason()


def test_a_port_nobody_listens_on_is_an_empty_list(scan_reason):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    assert diagnostics.listener_pids(port) == [], scan_reason()


def test_a_listener_the_scan_names_no_process_for_is_unknown(monkeypatch):
    monkeypatch.setattr(
        diagnostics, "scan_listeners", lambda port=None: [Listener("0.0.0.0", 8445, 0)], raising=False
    )
    assert diagnostics.listener_pids(8445) is None

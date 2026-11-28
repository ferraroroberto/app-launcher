"""The address and scheme of an app link (src/ports/app_links.py).

Open and Copy URL, on a running app and on an Other ports row, take the host the
page was opened at, else this PC's private address, else ``tailnet_host``. A
listener's scheme is kept only once a probe got an answer. The probe is fed each
platform's refusal number (probe fake ratchet). All hosts and addresses are
invented or from documentation ranges.
"""

from __future__ import annotations

import socket
from typing import List, Optional

import pytest
from starlette.requests import Request

from src import system_load
from src.ports import app_links

PRIVATE = "192.0.2.10"
STALE = "other-pc.example-tailnet.ts.net"
PHONE = "pc.example-tailnet.ts.net"
ECONNREFUSED = {"win32": 10061, "darwin": 61, "linux": 111}


@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    app_links.reset()
    monkeypatch.setattr(system_load, "private_ip", lambda: PRIVATE)
    yield
    app_links.reset()


def _request(host: str, **headers: str) -> Request:
    raw = [(b"host", host.encode())] + [(k.replace("_", "-").encode(), v.encode()) for k, v in headers.items()]
    return Request({
        "type": "http", "scheme": "http", "method": "GET", "path": "/", "query_string": b"",
        "headers": raw, "server": ("testserver", 80),
    })


@pytest.mark.parametrize(("page", "headers", "expected"), [
    (f"{PHONE}:8445", {}, PHONE),
    ("192.0.2.77:8445", {}, "192.0.2.77"),
    ("[2001:db8::7]:8445", {}, "[2001:db8::7]"),
    ("127.0.0.1:8445", {}, PRIVATE),
    ("localhost:8445", {}, PRIVATE),
    ("[::1]:8445", {}, PRIVATE),
    ("launcher.example.com", {"cf_ray": "abc"}, PRIVATE),  # the tunnel never reaches an app
])
def test_link_host_prefers_the_page_host_then_the_private_address(page, headers, expected) -> None:
    assert app_links.link_host(_request(page, **headers), STALE) == expected


def test_tailnet_host_is_only_the_last_choice_and_the_source_is_logged(monkeypatch, caplog) -> None:
    monkeypatch.setattr(system_load, "private_ip", lambda: None)
    with caplog.at_level("INFO", logger=app_links.__name__):
        for _ in range(3):
            assert app_links.link_host(_request("127.0.0.1"), f" {STALE} ") == STALE
        assert app_links.link_host(_request("127.0.0.1"), "") is None
    assert [r.getMessage() for r in caplog.records] == [
        f"ℹ️ app links: host {STALE} from tailnet_host",
        "ℹ️ app links: host unknown from nothing",
    ]


def test_a_failed_probe_is_tried_again_and_an_answer_is_kept(monkeypatch, caplog) -> None:
    answers: List[Optional[str]] = [None, "https"]
    monkeypatch.setattr(app_links, "probe_scheme", lambda _port: answers.pop(0))
    with caplog.at_level("INFO", logger=app_links.__name__):
        assert app_links.listener_scheme(11, 8501, now=0.0) == "http"
        assert app_links.listener_scheme(11, 8501, now=8.0) == "https"
        assert app_links.listener_scheme(11, 8501, now=999.0) == "https"  # no third probe
    assert "no answer" in caplog.records[0].getMessage()
    assert "scheme probe: https" in caplog.records[1].getMessage()


def test_a_listener_that_never_answers_is_probed_less_often(monkeypatch) -> None:
    probes: List[int] = []
    monkeypatch.setattr(app_links, "probe_scheme", lambda port: probes.append(port))
    quick = app_links.QUICK_RETRIES + 1
    for scan in range(quick + 3):
        app_links.listener_scheme(11, 8501, now=float(scan))
    assert len(probes) == quick
    app_links.listener_scheme(11, 8501, now=quick + app_links.SLOW_RETRY_SECONDS)
    assert len(probes) == quick + 1
    app_links.forget_gone_listeners(set())  # a gone listener starts over
    app_links.listener_scheme(11, 8501, now=quick + app_links.SLOW_RETRY_SECONDS)
    assert len(probes) == quick + 2


class _Reply:
    """A connected socket that answers ``data`` two bytes at a time."""

    def __init__(self, data: bytes) -> None:
        self.data = data

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        return False

    def settimeout(self, _seconds):
        pass

    def sendall(self, _data):
        pass

    def recv(self, size: int) -> bytes:
        out, self.data = self.data[:min(size, 2)], self.data[min(size, 2):]
        return out


@pytest.mark.parametrize("platform", sorted(ECONNREFUSED))
def test_probe_scheme_is_unknown_unless_the_listener_answered(monkeypatch, platform: str) -> None:
    for failure in (ConnectionRefusedError(ECONNREFUSED[platform], "refused"), socket.timeout("timed out")):
        def refuse(*_a, failure=failure, **_kw):
            raise failure

        monkeypatch.setattr(socket, "create_connection", refuse)
        assert app_links.probe_scheme(4242) is None

    monkeypatch.setattr(app_links, "detect_local_scheme", lambda _port: "http")
    for reply, expected in ((b"HTTP/1.1 405 No\r\n", "http"), (b"\x15\x03\x01\x00\x02", None), (b"", None)):
        monkeypatch.setattr(socket, "create_connection", lambda *_a, reply=reply, **_kw: _Reply(reply))
        assert app_links.probe_scheme(4242) == expected
    monkeypatch.setattr(app_links, "detect_local_scheme", lambda _port: "https")
    assert app_links.probe_scheme(4242) == "https"

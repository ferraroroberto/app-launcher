"""The connector's launcher client against a real loopback HTTP server: the
headers it sends (no proxy header, so the webapp still sees this PC), the
routes it refuses, and an unreachable webapp."""

from __future__ import annotations

import json
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from src.middleware.trust import is_pc_itself
from src.voice_connector.answers import LAUNCHER_DOWN, VoiceToolError
from src.voice_connector.launcher import LauncherClient, LauncherUnreachable
from src.voice_connector.tooling import sessions


@pytest.fixture
def webapp():
    seen = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            seen.append({"method": "GET", "path": self.path,
                         "headers": {k.lower(): v for k, v in self.headers.items()}})
            body = json.dumps({"sessions": []} if self.path.startswith("/api/claude-code/sessions")
                              else {"live_sessions": {"available": True}}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_address[1]}", seen
    server.shutdown()
    server.server_close()


def test_sends_its_origin_and_no_proxy_header(webapp):
    base, seen = webapp
    client = LauncherClient(0, base_url=base)
    assert sessions.list_sessions(client.get)["message"] == "No sessions are running."
    assert [r["path"] for r in seen] == ["/api/claude-code/sessions", "/api/board"]
    for request in seen:
        headers = request["headers"]
        assert headers["x-launcher-origin"] == "voice"
        assert is_pc_itself("127.0.0.1", headers), headers
        assert not {"cf-access-jwt-assertion", "authorization", "cookie"} & set(headers)


def test_refuses_a_route_that_changes_a_session(webapp):
    base, seen = webapp
    client = LauncherClient(0, base_url=base)
    for path in ("/api/claude-code/sessions/abc/input", "/api/board/issues/start",
                 "/api/claude-code/sessions/abc/stop", "/api/life-os/skills/x/launch"):  # term-app-exempt: the Life OS API path
        with pytest.raises(ValueError):
            client.get(path)
    assert seen == []


@pytest.fixture
def refused_port():
    """A port that refuses every connection for the whole test: bound so no
    other process can take it, never listening."""
    with socket.socket() as held:
        held.bind(("127.0.0.1", 0))
        yield held.getsockname()[1]


def test_an_unreachable_webapp_is_its_own_error(refused_port):
    client = LauncherClient(0, base_url=f"http://127.0.0.1:{refused_port}")
    with pytest.raises(LauncherUnreachable):
        client.get("/api/board")
    with pytest.raises(VoiceToolError) as raised:
        sessions.list_sessions(client.get)
    assert str(raised.value) == LAUNCHER_DOWN

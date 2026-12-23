"""The tray's health probe reads the webapp, never this PC's proxy or certificate settings.

A real HTTPS listener with a self-signed pair stands in for the webapp, and the environment
names a certificate bundle that does not know it.
"""

from __future__ import annotations

import ssl
import threading
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Iterator, List, Optional

import pytest

from app.tray import tray
from app.webapp.manager import (
    HEALTH_ANSWERING,
    HEALTH_BOUND_NOT_ANSWERING,
    HEALTH_TLS_REJECTED,
    WebappManager,
    WebappManagerConfig,
)
from app.webapp.routers.machine import apps
from src import remote_bind
from src.clients._loopback_http import pooled_request

DEAD_PROXY = "http://127.0.0.1:9"  # port-host-exempt: the discard port, where no proxy listens


@contextmanager
def _webapp(cert_dir: Optional[Path], status: int = 200) -> Iterator[WebappManager]:
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802 - the http.server hook name
            self.send_response(status)
            self.send_header("Content-Length", "2")
            self.end_headers()
            self.wfile.write(b"{}")

        def log_message(self, *args: object) -> None:
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)  # port-host-exempt: an ephemeral loopback listener
    server.handle_error = lambda *_a: None  # a refused handshake is the point, not noise
    if cert_dir is not None:
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(cert_dir / "cert.pem", cert_dir / "key.pem")
        server.socket = context.wrap_socket(server.socket, server_side=True, do_handshake_on_connect=False)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield WebappManager(WebappManagerConfig(
            remote_access=False, port=server.server_address[1], request_timeout_seconds=5.0))
    finally:
        server.shutdown()
        server.server_close()


@pytest.fixture
def certs(tmp_path: Path) -> Path:
    for name in ("webapp", "unrelated"):
        remote_bind.create_self_signed(tmp_path / name, ["127.0.0.1"])
    return tmp_path


def test_an_unrelated_ca_bundle_and_a_proxy_never_hide_a_healthy_webapp(certs, monkeypatch):
    for name in ("REQUESTS_CA_BUNDLE", "CURL_CA_BUNDLE"):
        monkeypatch.setenv(name, str(certs / "unrelated" / "cert.pem"))
    with _webapp(certs / "webapp") as manager:
        assert manager.probe_health() == HEALTH_ANSWERING
        assert apps._probe_health_sync(manager.base_url) == "up"
        for name in ("HTTPS_PROXY", "HTTP_PROXY", "https_proxy", "http_proxy"):
            monkeypatch.setenv(name, DEAD_PROXY)
        for name in ("NO_PROXY", "no_proxy"):
            monkeypatch.delenv(name, raising=False)
        assert manager.probe_health() == HEALTH_ANSWERING
        url = f"{manager.base_url}/healthz"
        assert pooled_request("GET", url, timeout=5, verify=False).status_code == 200


def test_a_tls_rejection_is_logged_as_itself_and_never_restarts(certs, monkeypatch):
    lines: List[str] = []
    monkeypatch.setattr(tray, "_wd_log", lines.append)
    monkeypatch.setattr(tray, "_notify", lambda *_a: None)
    app = tray.TrayApp.__new__(tray.TrayApp)
    app.respawn_guard = tray.RespawnGuard(lines.append)
    app.webapp_healer = app.escalation = None  # any use of either raises
    with _webapp(certs / "webapp") as app.manager:
        app.manager._session.verify = str(certs / "unrelated" / "cert.pem")
        assert app.manager.status().health == HEALTH_TLS_REJECTED
        assert app._probe_webapp() is False
        app._on_webapp_wedge(3)
        app.escalation = tray.Escalation(
            lambda: pytest.fail("restarted on a TLS rejection"), None, lines.append, None, None)
        app.escalation.heal_ran(OSError("an earlier restart failed"))
        app._heal_webapp(100)
        assert app._restart_webapp_for_heal() == "skipped: the webapp is there after all (health=tls_rejected)"
    assert lines[0].startswith("PROBE webapp state=tls_rejected in ") and "https: SSLError" in lines[0]
    assert lines[1].startswith("TLS-REJECTED webapp on :") and "not restarted" in lines[1]


def test_a_plain_http_webapp_that_fails_is_not_a_tls_rejection():
    with _webapp(None, status=500) as manager:
        assert manager.probe().health == HEALTH_BOUND_NOT_ANSWERING

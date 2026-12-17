"""The PC's loopback trust never extends to another site's page (rule loopback-csrf).

A browser on the PC sends a bodyless cross-site POST, and any WebSocket
handshake, to loopback without a preflight. So a write or a socket the browser
marks as another site's (``Sec-Fetch-Site: cross-site``, or an ``Origin`` that
is not the host) loses the loopback bypass. Reads, the launcher's own page and
non-browser callers keep it.
"""

from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from starlette.testclient import TestClient

from src.middleware.bearer import BearerTokenMiddleware


def _client() -> TestClient:
    app = FastAPI()
    cfg = SimpleNamespace(auth_token="scratch-token", api_tokens=[], delegate_token=None)
    app.add_middleware(BearerTokenMiddleware, get_config=lambda: cfg)

    @app.api_route("/api/jobs/{job_id}/run", methods=["GET", "POST"])
    async def run(job_id: str) -> dict:
        return {"ran": job_id}

    return TestClient(app, client=("127.0.0.1", 50000))


@pytest.mark.parametrize("method", ["POST", "PUT", "PATCH", "DELETE"])
def test_cross_site_write_over_loopback_is_refused(method):
    response = _client().request(method, "/api/jobs/nightly/run", headers={"sec-fetch-site": "cross-site"})
    assert response.status_code == 403


@pytest.mark.parametrize("site", ["same-origin", "same-site", "none", None])
def test_own_and_same_site_writes_keep_the_loopback_bypass(site):
    headers = {"sec-fetch-site": site} if site else {}
    response = _client().post("/api/jobs/nightly/run", headers=headers)
    assert response.status_code == 200


def test_cross_site_read_keeps_the_loopback_bypass():
    response = _client().get("/api/jobs/nightly/run", headers={"sec-fetch-site": "cross-site"})
    assert response.status_code == 200


def test_a_foreign_origin_write_over_loopback_is_refused():
    headers = {"origin": "https://evil.example", "host": "127.0.0.1:8445"}
    assert _client().post("/api/jobs/nightly/run", headers=headers).status_code == 403


def test_the_launchers_own_origin_keeps_the_loopback_bypass():
    headers = {"origin": "https://127.0.0.1:8445", "host": "127.0.0.1:8445"}
    assert _client().post("/api/jobs/nightly/run", headers=headers).status_code == 200


def _stub_socket(headers: dict) -> SimpleNamespace:
    cfg = SimpleNamespace(auth_token="scratch-token", api_tokens=[], webauthn_rp_id="", webauthn_origin="")
    return SimpleNamespace(
        app=SimpleNamespace(state=SimpleNamespace(webapp_config=cfg)),
        client=SimpleNamespace(host="127.0.0.1"),
        headers=headers,
        query_params={},
        url=SimpleNamespace(path="/api/screen/ws"),
    )


@pytest.mark.parametrize(
    "headers",
    [{"sec-fetch-site": "cross-site"}, {"origin": "https://evil.example", "host": "127.0.0.1:8445"},
     {"origin": "null", "host": "127.0.0.1:8445"}],
)
def test_terminal_websocket_refuses_another_sites_page_over_loopback(headers):
    from src.middleware.terminal_gate import ws_terminal_gate

    refusal = ws_terminal_gate(_stub_socket(headers), label="screen")
    assert refusal is not None and refusal[0] == 4403


@pytest.mark.parametrize("headers", [{}, {"origin": "https://127.0.0.1:8445", "host": "127.0.0.1:8445"}])
def test_terminal_websocket_keeps_the_pcs_own_callers(headers):
    from src.middleware.terminal_gate import ws_terminal_gate

    assert ws_terminal_gate(_stub_socket(headers), label="screen") is None


def test_job_stream_refuses_another_sites_page_over_loopback():
    from app.webapp import server

    local = TestClient(server.app, client=("127.0.0.1", 50000))
    with local.websocket_connect("/api/jobs/x/runs/y/stream", headers={"sec-fetch-site": "cross-site"}) as ws:
        assert ws.receive()["code"] == 4403
    with local.websocket_connect("/api/jobs/x/runs/y/stream") as ws:
        assert ws.receive()["code"] == 4404

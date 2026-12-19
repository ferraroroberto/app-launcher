"""URL tickets: no reusable credential in a URL, and a ticket opens one path once.

A WebSocket, an EventSource and a download link cannot send ``Authorization``,
so the page mints a ticket with its header and puts that in the URL. These
pin the ticket's three refusals (used twice, expired, another path), that the
mint keeps a narrowed token inside its scope, and that ``?token=`` itself
opens nothing.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from starlette.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from src.auth import api_tokens
from src.auth.url_tickets import TICKET_TTL_SECONDS, TicketStore
from src.auth.webauthn_gate import WebAuthnGate
from src.middleware.terminal_gate import terminal_http_gate
from tests._fixture_auth import AUTH, FIXTURE_TOKEN
from tests._url_ticket import MINT_HOST, mint_ticket

_RUN_STREAM = "/api/jobs/no-such-job/runs/20260101T000000/stream"
_ARTIFACT = "/api/jobs/no-such-job/runs/20260101T000000/artifacts/out.txt"


class _Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def store():
    clock = _Clock()
    return TicketStore(clock=clock), clock


def _remote(app) -> TestClient:
    return TestClient(app, client=(MINT_HOST, 50000))


def _close_code(client: TestClient, url: str) -> int:
    with pytest.raises(WebSocketDisconnect) as excinfo:
        with client.websocket_connect(url) as ws:
            ws.receive_json()
    return excinfo.value.code


# --------------------------------------------------------------- the store


def test_a_ticket_opens_its_path_once(store):
    tickets, _ = store
    ticket = tickets.mint("/api/x/ws")
    assert tickets.redeem(ticket, "/api/x/ws") is not None
    assert tickets.redeem(ticket, "/api/x/ws") is None


def test_an_expired_ticket_is_refused(store):
    tickets, clock = store
    ticket = tickets.mint("/api/x/ws")
    clock.now += TICKET_TTL_SECONDS
    assert tickets.redeem(ticket, "/api/x/ws") is None


def test_a_ticket_on_another_path_is_refused_and_spent(store):
    tickets, _ = store
    ticket = tickets.mint("/api/x/ws")
    assert tickets.redeem(ticket, "/api/y/ws") is None
    assert tickets.redeem(ticket, "/api/x/ws") is None, "a leaked ticket must not be retried"


def test_an_encoded_path_matches_the_decoded_route(store):
    tickets, _ = store
    ticket = tickets.mint("/api/jobs/a%20b/stream")
    assert tickets.redeem(ticket, "/api/jobs/a b/stream") is not None


# --------------------------------------------------------------- the mint


def test_the_mint_needs_the_header_credential(webapp_client):
    _, app, _ = webapp_client
    resp = _remote(app).post("/api/auth/ticket", json={"path": _RUN_STREAM})
    assert resp.status_code == 401


def test_the_mint_refuses_a_path_outside_the_api(webapp_client):
    _, app, _ = webapp_client
    resp = _remote(app).post("/api/auth/ticket", json={"path": "/"}, headers=AUTH)
    assert resp.status_code == 400


def test_a_job_scoped_token_cannot_mint_its_way_past_its_scope(webapp_client):
    _, app, _ = webapp_client
    record, raw = api_tokens.mint_token("deck", {"jobs": ["no-such-job"]})
    app.state.webapp_config.api_tokens = [record]
    assert mint_ticket(app, _RUN_STREAM, raw) == ""


# --------------------------------------------------------------- on the wire


def test_a_websocket_ticket_works_once(webapp_client):
    _, app, _ = webapp_client
    url = f"{_RUN_STREAM}?ticket={mint_ticket(app, _RUN_STREAM, FIXTURE_TOKEN)}"
    # 4404 = the gate passed and only the unknown-run lookup refused it.
    assert _close_code(_remote(app), url) == 4404
    assert _close_code(_remote(app), url) == 4401


def test_a_websocket_ticket_for_another_path_is_refused(webapp_client):
    _, app, _ = webapp_client
    ticket = mint_ticket(app, "/api/screen/ws", FIXTURE_TOKEN)
    assert _close_code(_remote(app), f"{_RUN_STREAM}?ticket={ticket}") == 4401


def test_a_websocket_bearer_in_the_query_is_refused(webapp_client):
    _, app, _ = webapp_client
    assert _close_code(_remote(app), f"{_RUN_STREAM}?token={FIXTURE_TOKEN}") == 4401


def test_a_download_ticket_works_once_and_the_token_never(webapp_client):
    _, app, _ = webapp_client
    client = _remote(app)
    url = f"{_ARTIFACT}?ticket={mint_ticket(app, _ARTIFACT, FIXTURE_TOKEN)}"
    # 404 = authenticated, and the run does not exist.
    assert client.get(url).status_code == 404
    assert client.get(url).status_code == 401
    assert client.get(f"{_ARTIFACT}?token={FIXTURE_TOKEN}").status_code == 401


def test_the_pc_itself_needs_no_ticket(webapp_client):
    _, app, _ = webapp_client
    loopback = TestClient(app, client=("127.0.0.1", 50000))
    assert _close_code(loopback, _RUN_STREAM) == 4404


# --------------------------------------------------------------- passkey leg


def _passkey_request(app, ticket) -> SimpleNamespace:
    return SimpleNamespace(
        url=SimpleNamespace(path="/api/transcribe/sessions/s1/events"),
        headers={},
        client=SimpleNamespace(host=MINT_HOST),
        app=app,
        state=SimpleNamespace(url_ticket=ticket),
    )


def test_a_ticket_stands_in_for_the_passkey_only_when_minted_with_it(webapp_client, tmp_path):
    _, app, _ = webapp_client
    cfg = app.state.webapp_config
    cfg.webauthn_rp_id = "pc.example.ts.net"
    cfg.webauthn_origin = "https://pc.example.ts.net:8445"
    gate = WebAuthnGate(devices_path=tmp_path / "devices.json")
    app.state.webauthn_gate = gate
    path = "/api/transcribe/sessions/s1/events"

    unlocked = app.state.url_tickets.redeem(
        mint_ticket(app, path, FIXTURE_TOKEN, gate.mint_local_token()), path,
    )
    assert unlocked is not None and unlocked.passkey_ok
    assert terminal_http_gate(_passkey_request(app, unlocked)) is None

    locked = app.state.url_tickets.redeem(mint_ticket(app, path, FIXTURE_TOKEN), path)
    assert locked is not None and not locked.passkey_ok
    assert terminal_http_gate(_passkey_request(app, locked)).status_code == 401

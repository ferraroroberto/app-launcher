"""Security contract: the outbound, webhook-replay and socket-ticket checks, each driven through this app's own code.

Contract: docs/ratchets/safety/security-ratchet.md ("Safe remote control"); the checks: the `fleet_ratchets.security_contract` helper.
"""

from __future__ import annotations

import hashlib
import hmac
import time
from typing import Any

import pytest
from fleet_ratchets.security_contract import (
    assert_redirect_to_metadata_refused,
    assert_replayed_delivery_refused,
    assert_ticket_single_use,
    redirecting_server,
)

from src.auth.url_tickets import TicketStore
from src.jobs.registry.config import job_from_dict
from src.jobs.registry.config_models import JobsConfig
from src.jobs_kinds import http_check_probe
from src.safe_outbound import OutboundRefused, fetch

WEBHOOK_SECRET = "contract-secret"
SOCKET_PATH = "/api/sessions/contract/ws"


def test_a_redirect_to_the_metadata_address_is_refused() -> None:
    assert_redirect_to_metadata_refused(lambda url: fetch(url, allow_loopback=True), refused=OutboundRefused)


def test_the_http_check_probe_refuses_a_redirect_to_the_metadata_address(capsys: pytest.CaptureFixture[str]) -> None:
    with redirecting_server("http://169.254.169.254/latest/meta-data/") as url:
        code = http_check_probe.main(["--url", url, "--allow-loopback"])
    out = capsys.readouterr().out
    assert code == 1
    assert "refused (metadata_address)" in out


def test_the_http_check_probe_refuses_a_redirect_to_the_lan(capsys: pytest.CaptureFixture[str]) -> None:
    with redirecting_server("http://192.168.1.1/") as url:
        code = http_check_probe.main(["--url", url, "--allow-loopback"])
    assert code == 1
    assert "refused (private_address)" in capsys.readouterr().out


def _hook_client(webapp_client: tuple, monkeypatch: pytest.MonkeyPatch, provider: str) -> tuple[Any, str, list[str]]:
    """The real `/hook` route over a job of `provider`, with the spawn replaced by a recorder."""
    from app.webapp.routers.jobs import jobs_webhook_routes as routes

    client, _, _ = webapp_client
    job = job_from_dict({
        "id": "contract-hook",
        "name": "Contract hook",
        "script_path": "C:/x/y.py",
        "webhook": {"provider": provider, "secret": WEBHOOK_SECRET},
    })
    spawned: list[str] = []

    async def record(*args: object, **kwargs: object) -> dict[str, str]:
        spawned.append(job.id)
        return {"run_id": "r"}

    monkeypatch.setattr(routes, "load_jobs", lambda: JobsConfig(jobs=[job]))
    monkeypatch.setattr(routes, "admit_and_spawn_http", record)
    return client, f"/api/jobs/{job.id}/hook", spawned


def test_a_replayed_github_delivery_is_refused(webapp_client: tuple, monkeypatch: pytest.MonkeyPatch) -> None:
    client, url, spawned = _hook_client(webapp_client, monkeypatch, "github")
    body = b"{}"
    headers = {
        "X-Hub-Signature-256": "sha256=" + hmac.new(WEBHOOK_SECRET.encode(), body, hashlib.sha256).hexdigest(),
        "X-GitHub-Delivery": "contract-delivery",
    }

    def deliver() -> bool:
        before = len(spawned)
        client.post(url, content=body, headers=headers)
        return len(spawned) > before

    assert_replayed_delivery_refused(deliver)


def test_a_replayed_generic_delivery_is_refused(webapp_client: tuple, monkeypatch: pytest.MonkeyPatch) -> None:
    client, url, spawned = _hook_client(webapp_client, monkeypatch, "generic")
    body = b"{}"
    ts = str(int(time.time()))
    signed = f"{ts}.contract-nonce.".encode() + body
    headers = {
        "X-Webhook-Timestamp": ts,
        "X-Webhook-Nonce": "contract-nonce",
        "X-Webhook-Signature": hmac.new(WEBHOOK_SECRET.encode(), signed, hashlib.sha256).hexdigest(),
    }

    def deliver() -> bool:
        before = len(spawned)
        client.post(url, content=body, headers=headers)
        return len(spawned) > before

    assert_replayed_delivery_refused(deliver)


def test_a_socket_ticket_opens_one_connection() -> None:
    store = TicketStore()
    assert_ticket_single_use(lambda: store.mint(SOCKET_PATH), lambda ticket: store.redeem(ticket, SOCKET_PATH) is not None)

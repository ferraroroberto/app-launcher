"""Settings > Email through folder-explorer: the switch (off by default) and
``GET /api/email/status`` with folder-explorer faked. Fake mail only."""

from __future__ import annotations

import pytest

from src import hub_endpoint
from src.clients import folder_explorer as fe


@pytest.fixture(autouse=True)
def _no_machine_address(monkeypatch, tmp_path):
    monkeypatch.delenv(hub_endpoint.env_var(fe.ENDPOINT_NAME), raising=False)
    monkeypatch.setattr(hub_endpoint, "endpoints_path", lambda: tmp_path / "endpoints.toml")


def _answers(monkeypatch, body=None, raises=None):
    asked = []

    def fake(method, url, **kwargs):
        asked.append(url)
        if raises is not None:
            raise raises
        return body

    monkeypatch.setattr(fe._loopback_http, "request", fake)
    return asked


def _switch(client, value):
    assert client.post("/api/config", json={"email_enabled": value}).status_code == 200


def _search_status(state="ok", reason=None):
    return {"schema_version": 1, "state": "ok", "reason": None,
            "emails": {"state": state, "reason": reason, "count": 0, "run": "ok"}}


def test_the_switch_is_off_by_default_and_answers_without_probing(webapp_client, monkeypatch):
    client, _, _ = webapp_client
    asked = _answers(monkeypatch, _search_status())
    assert client.get("/api/config").json()["email_enabled"] is False
    got = client.get("/api/email/status").json()
    assert (got["enabled"], got["state"]) == (False, "off")
    assert asked == []


def test_on_it_reads_the_three_states(webapp_client, monkeypatch):
    client, _, _ = webapp_client
    _switch(client, True)
    _answers(monkeypatch, _search_status())
    assert client.get("/api/email/status").json()["state"] == "available"
    _answers(monkeypatch, _search_status("not-configured", "no email folders are set"))
    got = client.get("/api/email/status").json()
    assert (got["enabled"], got["state"], got["reason"]) == (True, "not-set-up", "no email folders are set")
    _answers(monkeypatch, raises=fe.FolderExplorerError("refused", status=503))
    got = client.get("/api/email/status").json()
    assert (got["enabled"], got["state"]) == (True, "unreachable")
    assert set(got) == {"enabled", "state", "reason", "base_url"}


def test_the_switch_saves_and_refuses_a_non_boolean(webapp_client):
    from src.webapp_config import load_webapp_config

    client, app, overrides = webapp_client
    _switch(client, True)
    assert load_webapp_config(overrides["tmp_webapp_cfg_path"]).email_enabled is True
    assert client.post("/api/config", json={"email_enabled": "false"}).status_code == 400
    assert app.state.webapp_config.email_enabled is True
    _switch(client, False)
    assert client.get("/api/config").json()["email_enabled"] is False

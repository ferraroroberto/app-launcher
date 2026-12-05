"""Local hub: where the address comes from, the switch, and Settings saving one only after the hub answers."""
from __future__ import annotations

import json

import pytest

from src import hub_endpoint, middleware, notifications
from src.clients import hub_url
from src.webapp_config import load_webapp_config

_DEFAULT = hub_endpoint.DEFAULTS[hub_endpoint.LOCAL_LLM_HUB]
_MACHINE = "http://192.168.1.30:8000"


@pytest.fixture(autouse=True)
def _past_the_terminal_gate(monkeypatch):
    """``/api/tts/summarize`` is gated like the terminal; TestTtsGate covers that."""
    monkeypatch.setattr(middleware.trust, "LOOPBACK_HOSTS", frozenset({"testclient", "127.0.0.1", "::1"}))


def _hub_answers(monkeypatch, body=None, raises=None):
    """Stand in for the hub's /healthz; returns the URLs asked."""
    asked = []

    def fake(method, url, **kwargs):
        asked.append(url)
        if raises is not None:
            raise raises
        return {"ok": True, "service": "local-llm-hub"} if body is None else body

    monkeypatch.setattr(hub_url._loopback_http, "request", fake)
    return asked


def test_with_nothing_saved_the_config_says_the_default_is_in_use(webapp_client):
    client, _, _ = webapp_client
    body = client.get("/api/config").json()
    assert (body["llm_hub_url"], body["llm_hub_enabled"]) == ("", True)
    assert body["llm_hub_local_url"] == _DEFAULT
    assert body["llm_hub_in_use"] == {"url": _DEFAULT, "source": "default", "reason": ""}


@pytest.mark.parametrize("saved,expected", [("", _MACHINE), ("http://192.168.1.20:8000", "http://192.168.1.20:8000")])
def test_every_hub_call_follows_the_machine_file_unless_an_address_is_saved(
    webapp_client, monkeypatch, saved, expected
):
    client, app, overrides = webapp_client
    hub_endpoint.endpoints_path().write_text(f'local_llm_hub = "{_MACHINE}"\n', encoding="utf-8")
    app.state.webapp_config.llm_hub_url = saved
    asked = []
    monkeypatch.setattr(notifications.llm_client, "summarize", lambda base, *a, **k: asked.append(base) or "cause")

    overrides["llm"].summarize.return_value = "gist"
    assert client.post("/api/tts/summarize", json={"text": "a reply"}).status_code == 200
    assert client.get("/api/tts/health").json() == {"available": True}
    assert notifications.summarise_failure("boom", base_url=saved) == "cause"

    assert overrides["llm"].summarize.call_args.args[0] == expected
    assert overrides["tts"].health.call_args.args[0] == expected
    assert asked == [expected]
    # The button fills this machine's own answer, whatever is saved.
    assert client.get("/api/config").json()["llm_hub_local_url"] == _MACHINE


def test_a_broken_machine_file_is_unknown_with_its_reason_not_off(webapp_client):
    client, _, overrides = webapp_client
    hub_endpoint.endpoints_path().write_text('local_llm_hub = "not a url"\n', encoding="utf-8")
    health = client.get("/api/system/health").json()
    assert (health["verdict"], health["why"]) == ("unknown", "address")
    assert "not an http(s) URL" in health["reason"]
    assert client.get("/api/config").json()["llm_hub_in_use"]["source"] == "unknown"
    assert client.get("/api/tts/health").json() == {"available": False}
    overrides["tts"].health.assert_not_called()


def test_the_switch_turns_read_aloud_off_and_keeps_the_saved_address(webapp_client, monkeypatch):
    client, app, overrides = webapp_client
    _hub_answers(monkeypatch)
    assert client.post("/api/config", json={"llm_hub_url": "http://192.168.1.20:8000"}).status_code == 200
    assert client.post("/api/config", json={"llm_hub_enabled": False}).status_code == 200
    assert load_webapp_config().llm_hub_url == "http://192.168.1.20:8000"
    assert app.state.webapp_config.llm_hub_enabled is False
    assert client.get("/api/status").json()["tts"] is False
    assert client.get("/api/tts/health").json() == {"available": False}
    assert client.post("/api/tts/summarize", json={"text": "hi"}).status_code == 503
    overrides["tts"].health.assert_not_called()
    assert client.get("/api/system/health").json()["why"] == "disabled"
    assert client.post("/api/config", json={"llm_hub_enabled": "no"}).status_code == 400


# A file with no switch key wrote "off" as an empty address and the default on every save.
@pytest.mark.parametrize("stored,expected", [
    ({"llm_hub_url": ""}, ("", False)),
    ({"llm_hub_url": _DEFAULT}, ("", True)),
    ({"llm_hub_url": _MACHINE}, (_MACHINE, True)),
    ({"llm_hub_url": _DEFAULT, "llm_hub_enabled": True}, (_DEFAULT, True)),
    ({}, ("", True)),
])
def test_an_older_config_file_keeps_its_meaning(tmp_path, stored, expected):
    path = tmp_path / "older.json"
    path.write_text(json.dumps(stored), encoding="utf-8")
    cfg = load_webapp_config(path)
    assert (cfg.llm_hub_url, cfg.llm_hub_enabled) == expected


def test_setting_then_clearing_the_url_applies_without_a_restart(webapp_client, monkeypatch):
    client, app, _ = webapp_client
    asked = _hub_answers(monkeypatch)
    assert client.post("/api/config", json={"llm_hub_url": "http://192.168.1.20:8000/"}).status_code == 200
    assert asked == ["http://192.168.1.20:8000/healthz"]
    assert app.state.webapp_config.llm_hub_url == "http://192.168.1.20:8000"
    assert load_webapp_config().llm_hub_url == "http://192.168.1.20:8000"
    assert client.get("/api/config").json()["llm_hub_url"] == "http://192.168.1.20:8000"

    # Clearing needs no check: nothing is asked, and the hub stays on.
    assert client.post("/api/config", json={"llm_hub_url": ""}).status_code == 200
    assert asked == ["http://192.168.1.20:8000/healthz"]
    assert app.state.webapp_config.llm_hub_url == ""
    assert client.get("/api/status").json()["tts"] is True


def test_an_unreachable_url_is_refused_with_its_reason_and_nothing_is_saved(webapp_client, monkeypatch):
    client, app, _ = webapp_client
    _hub_answers(monkeypatch, raises=hub_url.HubUrlError(
        "local-llm-hub unreachable at http://192.168.1.20:8000/healthz (connection refused)", status=503))
    resp = client.post("/api/config", json={"llm_hub_url": "http://192.168.1.20:8000"})
    assert resp.status_code == 400
    assert resp.json()["detail"] == "Nothing answered at http://192.168.1.20:8000 within 3 s. Is the hub running?"
    assert app.state.webapp_config.llm_hub_url == ""
    assert load_webapp_config().llm_hub_url == ""


def test_something_that_is_not_a_hub_is_refused(webapp_client, monkeypatch):
    client, app, _ = webapp_client
    _hub_answers(monkeypatch, body={"ok": False})
    resp = client.post("/api/config", json={"llm_hub_url": "http://127.0.0.1:9999"})
    assert resp.status_code == 400
    assert "not as a local-llm-hub" in resp.json()["detail"]
    assert app.state.webapp_config.llm_hub_url == ""


@pytest.mark.parametrize("value", [
    "127.0.0.1:8000",                    # no scheme
    "ftp://127.0.0.1:8000",              # wrong scheme
    "http://example.com",                # a public host
    "http://8.8.8.8:8000",               # a public address
    "http://127.0.0.1:8000/v1",          # a path
    "http://127.0.0.1:8000/?x=1",        # a query
    "http://user:pw@127.0.0.1:8000",     # credentials
    "http://127.0.0.1:notaport",         # a bad port
    5,                                   # not text
])
def test_a_badly_shaped_url_is_refused_before_the_hub_is_asked(webapp_client, monkeypatch, value):
    client, app, _ = webapp_client
    asked = _hub_answers(monkeypatch)
    assert client.post("/api/config", json={"llm_hub_url": value}).status_code == 400
    assert asked == []
    assert app.state.webapp_config.llm_hub_url == ""


@pytest.mark.parametrize("value,expected", [
    ("  http://localhost:8000/ ", "http://localhost:8000"),
    ("https://192.168.0.5", "https://192.168.0.5"),
    ("http://100.64.1.2:8000", "http://100.64.1.2:8000"),
    ("", ""),
    ("   ", ""),
])
def test_normalize_accepts_loopback_and_lan_addresses(value, expected):
    assert hub_url.normalize(value) == expected

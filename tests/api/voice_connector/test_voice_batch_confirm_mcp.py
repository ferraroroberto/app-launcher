"""Batch confirm over MCP, run against every vendor path: routine owner-check
answers held, then carried out together by one ``confirm_all``, while a stop
keeps its own read-back; the switch read on every call; the quick off. A fake
launcher only: nothing reaches Cloudflare, a vendor or a real session."""

from __future__ import annotations

import pytest
from starlette.testclient import TestClient

from app.webapp.voice_connector.server import create_app
from src.voice_connector.guard import armed, batching
from src.voice_connector.standing.config import VENDORS, parse
from tests import _access_tokens as fake
from tests.api.voice_connector.test_voice_connector_mcp import _log_lines
from tests.api.voice_connector.test_voice_write_tools_mcp import (  # noqa: F401 - fixtures
    Session,
    _result,
    _text,
    armed_path,
    call_log,
    key,
    launcher,
)

OWNER = {"repo": "app-launcher", "kind": "validate-after", "group": "validate_to_close", "mark": None}


@pytest.fixture
def switch():
    return {"on": True}


@pytest.fixture
def client(key, call_log, launcher, armed_path, switch):
    cfg = parse({
        "enabled": True, "port": 1, "vendors": {v: True for v in VENDORS},
        "access_team_domain": fake.TEAM_DOMAIN, "access_audience": fake.AUDIENCE, "owner_email": fake.OWNER,
    })
    app = create_app(cfg, verifier=fake.verifier(fake.FakeKeySource(fake.key_set(key))),
                     call_log=call_log, version="test123", fetch=launcher.get, post=launcher.post,
                     armed_path=armed_path, batching_on=lambda: switch["on"])
    with TestClient(app, base_url="http://127.0.0.1") as test_client:
        yield test_client


@pytest.fixture
def checks(launcher):
    launcher.owner_items = [{**OWNER, "ref": "app-launcher#40", "title": "Dark mode"},
                            {**OWNER, "ref": "app-launcher#41", "title": "Light mode"}]


def _answers(launcher):
    return [body["owner"][0]["ref"] for path, body in launcher.writes if path == "/api/board/answers"]


@pytest.mark.parametrize("vendor", VENDORS)
def test_one_confirm_sends_every_routine_answer_and_leaves_the_stop_held(
        client, key, launcher, armed_path, call_log, checks, vendor):
    armed.arm(armed_path)
    s = Session(client, key, vendor)
    first = _result(s.call("answer_chief", {"item": "app-launcher#40", "choice": "Validated"}))
    assert "confirm_all" in first["message"]
    _result(s.call("answer_chief", {"item": "app-launcher#41", "choice": "Validated"}))
    stop = _result(s.call("stop_session", {"session": "lane"}))
    assert "confirm_all" not in stop["message"] and launcher.writes == []

    done = _result(s.call("confirm_all", {}))
    assert _answers(launcher) == ["app-launcher#40", "app-launcher#41"]
    assert "2 of 2" in done["message"] and done["still_waiting"] == [stop["summary"]]
    assert not any(path.endswith("/stop") for path, _ in launcher.writes)
    lines = _log_lines(call_log)
    assert [(x["vendor"], x["tool"], x["action"]) for x in lines[-3:]] == [
        (vendor, "confirm_all", "answer_chief"), (vendor, "confirm_all", "answer_chief"),
        (vendor, "confirm_all", "confirm_all:2")]

    # Nothing is left to batch, and the stop still takes its own confirm.
    assert s.call("confirm_all", {})["isError"] is True
    _result(s.call("confirm_action", {"confirm_id": stop["confirm_id"]}))
    assert any(path.endswith("/stop") for path, _ in launcher.writes)


@pytest.mark.parametrize("vendor", VENDORS)
def test_off_takes_effect_on_the_next_call_and_each_answer_confirms_alone(
        client, key, launcher, armed_path, checks, switch, vendor):
    armed.arm(armed_path)
    s = Session(client, key, vendor)
    held = _result(s.call("answer_chief", {"item": "app-launcher#40", "choice": "Validated"}))
    switch["on"] = False
    refused = s.call("confirm_all", {})
    assert refused["isError"] is True and batching.IS_OFF in _text(refused) and launcher.writes == []
    _result(s.call("confirm_action", {"confirm_id": held["confirm_id"]}))
    assert _answers(launcher) == ["app-launcher#40"]
    again = _result(s.call("answer_chief", {"item": "app-launcher#41", "choice": "Validated"}))
    assert "confirm_all" not in again["message"]


@pytest.mark.parametrize("vendor", VENDORS)
def test_turning_batching_off_by_voice_works_unarmed(client, key, launcher, call_log, vendor):
    result = _result(Session(client, key, vendor).call("turn_off_batching", {}))
    assert result["on"] is False and launcher.writes == [(batching.OFF_ROUTE, {})]
    assert _log_lines(call_log)[-1]["verdict"] == "off"


def test_confirm_all_is_a_write_that_needs_the_window(client, key, launcher):
    result = Session(client, key).call("confirm_all", {})
    assert result["isError"] is True and _text(result).endswith(armed.NOT_ARMED)

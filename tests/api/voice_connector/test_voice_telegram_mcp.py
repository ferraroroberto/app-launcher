"""``telegram_chats`` and ``telegram_send`` over MCP against the launcher's own
routes, with a fake Telegram: the hold, the one confirmed send, the expiry, a
chat switched off in between, and a call log without the message's text."""

from __future__ import annotations

import pytest
from starlette.testclient import TestClient

from app.webapp.voice_connector.server import create_app
from src.middleware.routes import terminal_guard_level
from src.voice_connector.guard import armed, guards
from src.voice_connector.guard.call_log import CallLog
from src.voice_connector.launcher import LauncherError
from src.voice_connector.standing import telegram_chats as tc
from src.voice_connector.standing.config import parse
from tests import _access_tokens as fake
from tests._pc_trust import treat_testclient_as_pc
from tests.api.voice_connector.test_voice_write_tools_mcp import Session, _result, _text

WORDS = "dinner is at eight"


@pytest.fixture
def sent(monkeypatch):
    out = []
    monkeypatch.setattr(tc, "_telegram", lambda token, chat_id, text: out.append((chat_id, text)))
    monkeypatch.setattr(tc, "_limit", tc.ChatLimit())
    return out


@pytest.fixture
def web(webapp_client, monkeypatch):
    treat_testclient_as_pc(monkeypatch)
    client, app, _ = webapp_client
    cfg = app.state.webapp_config
    cfg.telegram_bot_token = "tok"
    cfg.telegram_chats = [{"name": "Family", "kind": "group", "chat_id": "1"},
                          {"name": "Work", "kind": "channel", "chat_id": "2"}]
    cfg.voice_connector = {"telegram": {"enabled": True, "chats": {"family": True}}}
    return client, cfg


@pytest.fixture
def voice(web, tmp_path):
    client, _ = web

    def answer(resp):
        if resp.status_code >= 400:
            raise LauncherError(resp.status_code, resp.json()["detail"])
        return resp.json()

    key = fake.new_key()
    armed_path = tmp_path / "armed.json"
    armed.arm(armed_path)
    app = create_app(
        parse({"enabled": True, "port": 1, "vendors": {"grok": True}, "access_team_domain": fake.TEAM_DOMAIN,
               "access_audience": fake.AUDIENCE, "owner_email": fake.OWNER}),
        verifier=fake.verifier(fake.FakeKeySource(fake.key_set(key))), call_log=CallLog(tmp_path / "calls.log"),
        version="test123", fetch=lambda path, params=None: answer(client.get(path)),
        post=lambda path, body: (200, answer(client.post(path, json=dict(body)))),
        armed_path=armed_path, memory_path=tmp_path / "memory.json", watch=False)
    with TestClient(app, base_url="http://127.0.0.1") as c:
        yield Session(c, key), tmp_path / "calls.log"


def test_a_message_is_held_sent_once_and_never_logged(voice, sent):
    session, log = voice
    assert _result(session.call("telegram_chats", {}))["chats"] == [{"name": "Family", "kind": "group"}]
    held = _result(session.call("telegram_send", {"chat": "family", "text": WORDS}))
    assert WORDS in held["summary"] and sent == []
    # Another tool that lists what waits must not carry the words into the log.
    session.call("confirm_all", {})
    confirm = {"confirm_id": held["confirm_id"]}
    assert "Sent to Family" in _result(session.call("confirm_action", confirm))["message"]
    assert sent == [("1", tc.SIGNATURE + WORDS)]
    assert session.call("confirm_action", confirm)["isError"] is True and len(sent) == 1
    logged = log.read_text(encoding="utf-8")
    assert WORDS not in logged and "Family" in logged and f'"text_length": {len(WORDS)}' in logged


def test_an_expired_confirm_sends_nothing(voice, sent, monkeypatch):
    session, _ = voice
    monkeypatch.setattr(guards, "CONFIRM_TTL_S", -1.0)
    held = _result(session.call("telegram_send", {"chat": "Family", "text": WORDS}))
    assert "expired" in _text(session.call("confirm_action", {"confirm_id": held["confirm_id"]})) and sent == []


@pytest.mark.parametrize("chat", ["Work", "Nobody", "Fam"])
def test_an_off_or_unknown_chat_names_the_reachable_ones(voice, sent, chat):
    said = _text(voice[0].call("telegram_send", {"chat": chat, "text": WORDS}))
    assert "The chats are: Family." in said and sent == []


def test_a_secret_and_a_long_message_are_refused(voice, sent):
    assert "password" in _text(voice[0].call("telegram_send", {"chat": "Family", "text": "the password is hunter22"}))
    assert "1000" in _text(voice[0].call("telegram_send", {"chat": "Family", "text": "x" * 1001})) and sent == []


def test_a_chat_switched_off_before_the_yes_gets_nothing(voice, web, sent):
    held = _result(voice[0].call("telegram_send", {"chat": "Family", "text": WORDS}))
    web[1].voice_connector = {"telegram": {"enabled": False, "chats": {"family": True}}}
    said = _text(voice[0].call("confirm_action", {"confirm_id": held["confirm_id"]}))
    assert "not switched on" in said and sent == []


def test_the_routes_take_the_passkey_and_show_no_chat_id(web, sent):
    client, _ = web
    assert terminal_guard_level("/api/voice-connector/telegram/send") == "passkey"
    assert client.get("/api/voice-connector").json()["telegram"]["chats"] == [
        {"id": "family", "name": "Family", "kind": "group", "on": True},
        {"id": "work", "name": "Work", "kind": "channel", "on": False}]
    refused = client.post("/api/voice-connector/telegram/send", json={"chat": "Family", "text": "hi"},
                          headers={"cf-ray": "abc123-AMS"})
    assert refused.status_code == 403 and sent == []

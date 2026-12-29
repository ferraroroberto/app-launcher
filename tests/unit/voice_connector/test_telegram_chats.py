"""Voice messages to Telegram, launcher side: which chats are listed and
reachable, the limits, and what a failed send says. The transport is a fake."""

from __future__ import annotations

import socket
import urllib.error

import pytest

from src.notify import NotifierError
from src.voice_connector.standing import switches
from src.voice_connector.standing import telegram_chats as tc
from src.webapp_config import WebappConfig, load_webapp_config, save_webapp_config

FAMILY = {"name": "Family", "kind": "group", "chat_id": "-100"}


def _cfg(on=("family",), enabled=True, **fields):
    base = {"telegram_bot_token": "tok", "telegram_chat_id": "alerts-id", "telegram_chats": [FAMILY],
            "voice_connector": {"telegram": {"enabled": enabled, "chats": {k: True for k in on}}}}
    return WebappConfig(**{**base, **fields})


class Wire:
    def __init__(self, error=None):
        self.sent, self.error = [], error

    def __call__(self, token, chat_id, text):
        self.sent.append((token, chat_id, text))
        if self.error:
            raise self.error


def _failed(cause):
    exc = NotifierError("Telegram request failed")
    exc.__cause__ = cause
    return exc


def test_everything_is_off_until_switched_on_and_ids_stay_out():
    described = tc.describe(_cfg(voice_connector={}))
    assert described == {"enabled": False, "chats": [
        {"id": "coding-alerts", "name": "Coding alerts", "kind": "group", "on": False},
        {"id": "family", "name": "Family", "kind": "group", "on": False}]}
    assert tc.reachable(_cfg(voice_connector={})) == []
    off = _cfg(enabled=False)
    assert tc.reachable(off) == [] and tc.describe(off)["chats"][1]["on"] is True
    assert [c.name for c in tc.reachable(_cfg())] == ["Family"]
    assert tc.chats(_cfg(telegram_bot_token="")) == []


def test_an_unusable_entry_is_left_out():
    rows = [FAMILY, {"name": "Family", "kind": "group", "chat_id": "2"}, {"name": "X", "kind": "bot", "chat_id": "3"},
            {"name": "Y", "kind": "direct"}]
    assert [c.name for c in tc.chats(_cfg(telegram_chat_id="", telegram_chats=rows))] == ["Family"]


def test_the_switches_and_chats_survive_a_save(tmp_path):
    block = switches.switched({"port": 1}, "telegram", True)
    block = switches.switched(block, "telegram:family", True)
    path = tmp_path / "c.json"
    save_webapp_config(_cfg(voice_connector=block), path)
    loaded = load_webapp_config(path)
    assert loaded.voice_connector["port"] == 1 and [c.name for c in tc.reachable(loaded)] == ["Family"]
    with pytest.raises(switches.SwitchError):
        switches.switched({}, "telegram:Not A Key", True)


def test_a_send_goes_once_to_the_named_chat_with_its_signature():
    wire = Wire()
    assert tc.send(_cfg(), "FAMILY", " hi ", limit=tc.ChatLimit(), transport=wire) == {"chat": "Family", "length": 2}
    assert wire.sent == [("tok", "-100", tc.SIGNATURE + "hi")]


@pytest.mark.parametrize("chat, text, status", [
    ("coding alerts", "hi", 404), ("nobody", "hi", 404), ("family", " ", 422),
    ("family", "x" * (tc.MAX_CHARS + 1), 422), ("family", None, 422)])
def test_a_refused_send_reaches_nobody(chat, text, status):
    wire = Wire()
    with pytest.raises(tc.SendError) as caught:
        tc.send(_cfg(), chat, text, limit=tc.ChatLimit(), transport=wire)
    assert caught.value.status == status and wire.sent == []


def test_a_chat_takes_five_messages_in_ten_minutes():
    now = [0.0]
    limit, wire = tc.ChatLimit(clock=lambda: now[0]), Wire()
    for _ in range(tc.MAX_PER_WINDOW):
        tc.send(_cfg(), "family", "hi", limit=limit, transport=wire)
    with pytest.raises(tc.SendError) as caught:
        tc.send(_cfg(), "family", "hi", limit=limit, transport=wire)
    assert caught.value.status == 429 and len(wire.sent) == tc.MAX_PER_WINDOW
    now[0] = tc.RATE_WINDOW_S
    tc.send(_cfg(), "family", "hi", limit=limit, transport=wire)


@pytest.mark.parametrize("cause, status, words", [
    (urllib.error.HTTPError("u", 403, "Forbidden", None, None), 502, "not in that chat"),
    (urllib.error.HTTPError("u", 400, "Bad", None, None), 502, "press Start"),
    (urllib.error.URLError(socket.gaierror()), 502, "nothing was sent"),
    (urllib.error.HTTPError("u", 502, "Bad gateway", None, None), 504, "may or may not"),
    (TimeoutError(), 504, "may or may not")])
def test_a_failure_says_whether_it_may_have_arrived(cause, status, words, caplog):
    wire = Wire(_failed(cause))
    with pytest.raises(tc.SendError) as caught:
        tc.send(_cfg(), "family", "private words", limit=tc.ChatLimit(), transport=wire)
    assert caught.value.status == status and words in str(caught.value) and len(wire.sent) == 1
    assert "private words" not in caplog.text and "-100" not in caplog.text

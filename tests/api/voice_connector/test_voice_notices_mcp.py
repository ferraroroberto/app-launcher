"""Proactive updates over MCP streamable HTTP on every vendor path: the same
``get_updates`` tool and the same notices on any tool's reply for Claude,
Grok, ChatGPT and Gemini, each notice handed out once, and nothing of it while
every update kind is off. Nothing calls Cloudflare, a vendor or a session."""

from __future__ import annotations

import time

import pytest
from starlette.testclient import TestClient

from app.webapp.voice_connector.server import create_app
from src.voice_connector import notices
from src.voice_connector.call_log import CallLog
from src.voice_connector.config import VENDORS, parse
from src.voice_connector.notices import NoticeQueue
from tests import _access_tokens as fake
from tests._voice_launcher import CHIEF_SID, FakeLauncher, card, row
from tests.api.voice_connector.test_voice_connector_mcp import (
    _message,
    _open_session,
    _rpc,
)


@pytest.fixture(scope="module")
def key():
    return fake.new_key()


def _client(key, tmp_path, notify, queue=None, launcher=None, watch=False):
    cfg = parse({
        "enabled": True, "port": 1, "vendors": {v: True for v in VENDORS}, "notify": notify,
        "access_team_domain": fake.TEAM_DOMAIN, "access_audience": fake.AUDIENCE, "owner_email": fake.OWNER,
    })
    if launcher is None:
        launcher = FakeLauncher()
        launcher.sessions = [row(CHIEF_SID, label="chief")]
        launcher.cards = [card(CHIEF_SID, "idle")]
    app = create_app(cfg, verifier=fake.verifier(fake.FakeKeySource(fake.key_set(key))),
                     call_log=CallLog(tmp_path / "voice-connector.log"), version="test123",
                     fetch=launcher.get, post=launcher.post, armed_path=tmp_path / "armed.json",
                     notice_queue=queue, watch=watch)
    return TestClient(app, base_url="http://127.0.0.1")


def _call(client, token, path, session, name, msg_id):
    reply = _message(_rpc(client, path, token, "tools/call", {"name": name, "arguments": {}},
                          msg_id=msg_id, session=session))
    return reply["result"]


@pytest.mark.parametrize("vendor", VENDORS)
def test_every_vendor_path_hears_the_updates_once(key, tmp_path, vendor):
    queue = NoticeQueue()
    path = f"/{vendor}/mcp"
    with _client(key, tmp_path, {"turn_ended": True}, queue) as client:
        token = fake.sign(key)
        session = _open_session(client, path, token)
        listed = _message(_rpc(client, path, token, "tools/list", msg_id=2, session=session))
        assert "get_updates" in {t["name"] for t in listed["result"]["tools"]}

        queue.add("turn_ended", "demo-3183 finished its turn.")
        got = _call(client, token, path, session, "get_updates", 3)["structuredContent"]["result"]
        assert got["notices"] == [{"kind": "turn_ended", "text": "demo-3183 finished its turn."}]
        assert _call(client, token, path, session, "get_updates", 4)["structuredContent"]["result"]["notices"] == []

        # Any other tool's reply carries what came in since, spoken and structured.
        queue.add("turn_ended", "The chief finished its turn.")
        listed = _call(client, token, path, session, "list_sessions", 5)
        assert listed["structuredContent"]["result"]["notices"][0]["text"] == "The chief finished its turn."
        assert listed["content"][-1]["text"] == "Updates for the owner: The chief finished its turn."
        queue.add("action", "Lane waits for your yes to run a tool.")
        assert _call(client, token, path, session, "ping", 6)["content"][-1]["text"].endswith("run a tool.")
        assert len(_call(client, token, path, session, "ping", 7)["content"]) == 1


def test_one_queue_is_heard_by_whichever_vendor_calls_first(key, tmp_path):
    queue = NoticeQueue()
    with _client(key, tmp_path, {"message": True}, queue) as client:
        token = fake.sign(key)
        sessions = {v: _open_session(client, f"/{v}/mcp", token) for v in ("claude", "gemini")}
        queue.add("message", "The chief asks: Ship it?")
        first = _call(client, token, "/gemini/mcp", sessions["gemini"], "get_updates", 2)
        second = _call(client, token, "/claude/mcp", sessions["claude"], "get_updates", 3)
        assert len(first["structuredContent"]["result"]["notices"]) == 1
        assert second["structuredContent"]["result"]["notices"] == []


def test_with_every_kind_off_no_vendor_has_updates(key, tmp_path):
    with _client(key, tmp_path, {}) as client:
        token = fake.sign(key)
        for vendor in VENDORS:
            path = f"/{vendor}/mcp"
            session = _open_session(client, path, token)
            listed = _message(_rpc(client, path, token, "tools/list", msg_id=2, session=session))
            assert "get_updates" not in {t["name"] for t in listed["result"]["tools"]}
            assert "notices" not in _call(client, token, path, session, "list_sessions", 3)["structuredContent"]["result"]


def test_the_running_connector_watches_the_launcher(key, tmp_path, monkeypatch):
    monkeypatch.setattr(notices, "POLL_S", 0.05)
    launcher = FakeLauncher()
    launcher.sessions = [row(CHIEF_SID, label="chief")]
    launcher.cards = [card(CHIEF_SID, "working")]
    queue = NoticeQueue()
    with _client(key, tmp_path, {"turn_ended": True}, queue, launcher, watch=True):
        deadline = time.monotonic() + 5
        while not launcher.calls and time.monotonic() < deadline:
            time.sleep(0.05)
        launcher.cards = [card(CHIEF_SID, "idle")]
        while not len(queue) and time.monotonic() < deadline:
            time.sleep(0.05)
        assert queue.take() == [{"kind": "turn_ended", "text": "The chief finished its turn."}]

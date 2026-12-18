"""The owner's standing notes over MCP streamable HTTP on every vendor path:
the same three deliveries (the instructions of each new connection,
``recall``, the first tool call of each connection) and the same held
``remember`` and ``forget`` for Claude, Grok, ChatGPT and Gemini. Nothing
calls Cloudflare, a vendor or a session."""

from __future__ import annotations

import pytest
from starlette.testclient import TestClient

from app.webapp.voice_connector.server import create_app
from src.voice_connector import armed, memory
from src.voice_connector.call_log import CallLog
from src.voice_connector.config import VENDORS, parse
from tests import _access_tokens as fake
from tests._voice_launcher import CHIEF_SID, FakeLauncher, card, row
from tests.api.voice_connector.test_voice_connector_mcp import (
    _message,
    _open_session,
    _rpc,
)

NOTE = "chief means the fleet's chief session, not a chat bot"


@pytest.fixture(scope="module")
def key():
    return fake.new_key()


@pytest.fixture
def memory_path(tmp_path):
    return tmp_path / "memory.json"


@pytest.fixture
def armed_path(tmp_path):
    return tmp_path / "armed.json"


@pytest.fixture
def client(key, tmp_path, memory_path, armed_path):
    cfg = parse({
        "enabled": True, "port": 1, "vendors": {v: True for v in VENDORS},
        "access_team_domain": fake.TEAM_DOMAIN, "access_audience": fake.AUDIENCE, "owner_email": fake.OWNER,
    })
    launcher = FakeLauncher()
    launcher.sessions = [row(CHIEF_SID, label="chief")]
    launcher.cards = [card(CHIEF_SID, "idle")]
    app = create_app(cfg, verifier=fake.verifier(fake.FakeKeySource(fake.key_set(key))),
                     call_log=CallLog(tmp_path / "voice-connector.log"), version="test123",
                     fetch=launcher.get, post=launcher.post, armed_path=armed_path,
                     memory_path=memory_path, watch=False)
    with TestClient(app, base_url="http://127.0.0.1") as c:
        yield c


def _initialize(client, path, token):
    response = _rpc(client, path, token, "initialize", {
        "protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "test", "version": "0"},
    })
    return _message(response)["result"]


def _call(client, token, path, session, name, msg_id, arguments=None):
    reply = _message(_rpc(client, path, token, "tools/call", {"name": name, "arguments": arguments or {}},
                          msg_id=msg_id, session=session))
    return reply["result"]


@pytest.mark.parametrize("vendor", VENDORS)
def test_every_vendor_path_hears_the_notes_three_ways(client, key, memory_path, vendor):
    path = f"/{vendor}/mcp"
    token = fake.sign(key)
    assert "standing notes" not in _initialize(client, path, token)["instructions"].split("call recall")[1]

    # A note saved after the server was built reaches the next connection's instructions.
    memory.add(NOTE, memory_path)
    assert NOTE in _initialize(client, path, token)["instructions"]

    session = _open_session(client, path, token)
    got = _call(client, token, path, session, "recall", 2)["structuredContent"]["result"]
    assert got["notes"] == [{"number": 1, "text": NOTE}]

    # recall counted as hearing them, so another tool on this connection carries nothing more.
    assert "standing_notes" not in _call(client, token, path, session, "list_sessions", 3)["structuredContent"]["result"]

    # A new connection that never calls recall hears them on its first answered call, once.
    other = _open_session(client, path, token)
    first = _call(client, token, path, other, "list_sessions", 2)
    assert first["structuredContent"]["result"]["standing_notes"] == [{"number": 1, "text": NOTE}]
    assert first["content"][-1]["text"].endswith(f"1. {NOTE}")
    assert len(_call(client, token, path, other, "ping", 3)["content"]) == 1


@pytest.mark.parametrize("vendor", VENDORS)
def test_every_vendor_path_remembers_and_forgets_only_after_the_yes(client, key, memory_path, armed_path, vendor):
    path = f"/{vendor}/mcp"
    token = fake.sign(key)
    session = _open_session(client, path, token)

    # Outside the armed window nothing is held or saved.
    refused = _call(client, token, path, session, "remember", 2, {"text": NOTE})
    assert refused["isError"] and "not armed" in refused["content"][0]["text"]

    armed.arm(armed_path)
    held = _call(client, token, path, session, "remember", 3, {"text": NOTE})["structuredContent"]["result"]
    assert memory.notes(memory_path) == []
    done = _call(client, token, path, session, "confirm_action", 4, {"confirm_id": held["confirm_id"]})
    assert not done.get("isError")
    assert [n["text"] for n in memory.notes(memory_path)] == [NOTE]

    held = _call(client, token, path, session, "forget", 5, {"note": "1"})["structuredContent"]["result"]
    assert held["summary"] == f"Forget this note: {NOTE}"
    assert len(memory.notes(memory_path)) == 1
    _call(client, token, path, session, "confirm_action", 6, {"confirm_id": held["confirm_id"]})
    assert memory.notes(memory_path) == []


def test_a_secret_is_never_held(client, key, armed_path):
    armed.arm(armed_path)
    token = fake.sign(key)
    session = _open_session(client, "/grok/mcp", token)
    refused = _call(client, token, "/grok/mcp", session, "remember", 2,
                    {"text": "the password is hunter22"})
    assert refused["isError"] and "credentials" in refused["content"][0]["text"]


def test_an_unreadable_memory_is_said_not_hidden(client, key, memory_path):
    memory_path.write_text("{not json", encoding="utf-8")
    token = fake.sign(key)
    assert "could not be read" in _initialize(client, "/claude/mcp", token)["instructions"]
    session = _open_session(client, "/claude/mcp", token)
    answer = _call(client, token, "/claude/mcp", session, "recall", 2)
    assert answer["isError"] and "could not be read" in answer["content"][0]["text"]

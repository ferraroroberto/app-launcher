"""The read tools over MCP streamable HTTP, behind the Access gate, against a
fake launcher: the tool list, a call's structured answer, a spoken refusal,
and the call log's session field. Nothing calls Cloudflare, a vendor or a
real session."""

from __future__ import annotations

import json

import pytest
from starlette.testclient import TestClient

from app.webapp.voice_connector.server import create_app
from src.voice_connector.answers import LAUNCHER_DOWN
from src.voice_connector.call_log import CallLog
from src.voice_connector.config import parse
from tests import _access_tokens as fake
from tests._voice_launcher import (
    CHIEF_SID,
    LANE_SID,
    FakeLauncher,
    Transcript,
    card,
    row,
)
from tests.api.voice_connector.test_voice_connector_mcp import (
    _log_lines,
    _message,
    _open_session,
    _rpc,
)

READ_TOOLS = {
    "status", "list_sessions", "read_output", "wait_for_reply", "list_pending_prompts", "list_past_conversations",
    "read_chief_plan", "list_skills", "list_conversations", "search_conversations",
}


@pytest.fixture(scope="module")
def key():
    return fake.new_key()


@pytest.fixture
def launcher():
    f = FakeLauncher()
    f.sessions = [row(CHIEF_SID, label="chief", manual_title="Chief", board_status="idle"),
                  row(LANE_SID, manual_title="Lane")]
    f.cards = [card(CHIEF_SID, "idle"), card(LANE_SID, "working")]
    t = Transcript()
    t.add("assistant", "The chief's last word")
    f.transcripts[CHIEF_SID] = t
    return f


@pytest.fixture
def call_log(tmp_path):
    return CallLog(tmp_path / "voice-connector.log")


@pytest.fixture
def client(key, call_log, launcher, tmp_path):
    cfg = parse({
        "enabled": True, "port": 1, "vendors": {"grok": True},
        "access_team_domain": fake.TEAM_DOMAIN, "access_audience": fake.AUDIENCE, "owner_email": fake.OWNER,
    })
    app = create_app(cfg, verifier=fake.verifier(fake.FakeKeySource(fake.key_set(key))),
                     call_log=call_log, version="test123", fetch=launcher.get, post=launcher.post,
                     armed_path=tmp_path / "armed.json")
    with TestClient(app, base_url="http://127.0.0.1") as test_client:
        yield test_client


def _call(client, token, session, name, arguments, msg_id):
    reply = _message(_rpc(client, "/grok/mcp", token, "tools/call",
                          {"name": name, "arguments": arguments}, msg_id=msg_id, session=session))
    return reply["result"]


def test_read_tools_are_listed_read_only_with_one_sentence_each(client, key):
    token = fake.sign(key)
    session = _open_session(client, "/grok/mcp", token)
    listed = _message(_rpc(client, "/grok/mcp", token, "tools/list", msg_id=2, session=session))
    tools = {t["name"]: t for t in listed["result"]["tools"]}
    assert READ_TOOLS <= set(tools)
    for name in READ_TOOLS:
        assert tools[name]["annotations"]["readOnlyHint"] is True, name
        assert tools[name]["description"].count(". ") == 0, name


def test_read_tools_answer_over_mcp_and_log_the_session(client, key, call_log):
    token = fake.sign(key)
    session = _open_session(client, "/grok/mcp", token)

    status = _call(client, token, session, "status", {}, 3)
    assert status["structuredContent"]["result"]["vendor"] == "grok"
    assert status["structuredContent"]["result"]["writes"] == "not armed"

    listed = _call(client, token, session, "list_sessions", {}, 4)["structuredContent"]["result"]
    assert [s["id"] for s in listed["sessions"]] == [CHIEF_SID[:8], LANE_SID[:8]]

    said = _call(client, token, session, "read_output", {"session": "chief"}, 5)
    assert said["structuredContent"]["result"]["text"] == "The chief's last word"

    lines = [line for line in _log_lines(call_log) if line["tool"] != "-"]
    assert [(line["tool"], line["verdict"], line["session"]) for line in lines] == [
        ("status", "ok", "-"), ("list_sessions", "ok", "-"), ("read_output", "ok", CHIEF_SID[:8]),
    ]


def test_an_unknown_session_is_a_spoken_error(client, key, call_log):
    token = fake.sign(key)
    session = _open_session(client, "/grok/mcp", token)
    result = _call(client, token, session, "read_output", {"session": "nobody"}, 3)
    assert result["isError"] is True
    text = result["content"][0]["text"]
    assert "No session is called nobody" in text and LANE_SID[:8] in text
    assert _log_lines(call_log)[-1]["verdict"] == "refused"


def test_launcher_down_is_a_distinct_error_over_mcp(client, key, launcher):
    token = fake.sign(key)
    session = _open_session(client, "/grok/mcp", token)
    launcher.down = True
    result = _call(client, token, session, "list_sessions", {}, 3)
    assert result["isError"] is True and result["content"][0]["text"].endswith(LAUNCHER_DOWN)


def test_the_log_holds_what_a_read_tool_was_asked_and_answered(client, key, call_log):
    token = fake.sign(key)
    session = _open_session(client, "/grok/mcp", token)
    _call(client, token, session, "search_conversations", {"query": "my private worry"}, 3)
    line = json.loads(call_log.path.read_text(encoding="utf-8").splitlines()[-1])
    assert line["text_length"] == len("my private worry")
    assert line["request"] == {"query": "my private worry"}
    assert line["response"]["message"] == "No conversation matches that."

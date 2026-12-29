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
from src.voice_connector.guard.call_log import CallLog
from src.voice_connector.standing.config import parse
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
    _answer,
    _log_lines,
    _message,
    _open_session,
    _rpc,
)

READ_TOOLS = {
    "status", "list_sessions", "find_session", "read_output", "wait_for_reply", "list_pending_prompts", "list_past_conversations",
    "read_chief_plan", "list_skills", "list_conversations", "search_conversations",
    "read_issue", "list_owner_checks", "read_proof", "read_plan_groups", "list_design_findings",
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
    assert _answer(status)["vendor"] == "grok"
    assert _answer(status)["writes"] == "not armed"

    listed = _answer(_call(client, token, session, "list_sessions", {}, 4))
    assert [s["id"] for s in listed["sessions"]] == [CHIEF_SID[:8], LANE_SID[:8]]

    said = _call(client, token, session, "read_output", {"session": "chief"}, 5)
    assert _answer(said)["text"] == "The chief's last word"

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


def test_a_proof_comes_back_with_its_screenshots_as_images(client, key, call_log, launcher):
    launcher.records["/api/board/proof/demo-app/21/detail"] = {
        "repo": "demo-app", "pr": 21, "issue": 5, "verdict": {"state": "doubt", "doubts": ["a", "b"], "criteria": []},
        "owner_notes": [], "comment_notes": [], "owner_check": None,
        "proof": {"state": "available", "title": "Toast", "text": "Layout lint: clean", "note": "",
                  "shots": [{"label": "The toast shows (phone light)", "png_base64": "aGVsbG8="}]},
    }
    token = fake.sign(key)
    session = _open_session(client, "/grok/mcp", token)

    result = _call(client, token, session, "read_proof", {"repo": "demo-app", "number": 21}, 3)
    images = [c for c in result["content"] if c["type"] == "image"]
    assert [(i["data"], i["mimeType"]) for i in images] == [("aGVsbG8=", "image/png")]
    assert result["structuredContent"]["proof"]["screenshots"] == ["The toast shows (phone light)"]
    assert result["structuredContent"]["summary"] == "demo-app PR 21: 2 doubts"
    assert "aGVsbG8=" not in call_log.path.read_text(encoding="utf-8")

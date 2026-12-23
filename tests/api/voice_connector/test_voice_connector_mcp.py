"""The voice connector end to end over MCP streamable HTTP, with a fake Access
team: the token gate, the vendor paths and both tools. Nothing calls
Cloudflare or a vendor."""

from __future__ import annotations

import json

import pytest
from starlette.testclient import TestClient

from app.webapp.voice_connector.server import create_app
from src.voice_connector.guard.call_log import CallLog
from src.voice_connector.standing.config import parse
from src.voice_connector.tooling.tools import PING_SENTENCE
from tests import _access_tokens as fake
from tests._voice_launcher import FakeLauncher

ACCEPT = "application/json, text/event-stream"
NOTE = "a private note the log keeps whole for audit"


@pytest.fixture(scope="module")
def key():
    return fake.new_key()


@pytest.fixture
def call_log(tmp_path):
    return CallLog(tmp_path / "voice-connector.log")


@pytest.fixture
def client(key, call_log):
    cfg = parse({
        "enabled": True,
        "port": 1,
        "vendors": {"claude": True, "grok": True},
        "access_team_domain": fake.TEAM_DOMAIN,
        "access_audience": fake.AUDIENCE,
        "owner_email": fake.OWNER,
    })
    app = create_app(
        cfg,
        verifier=fake.verifier(fake.FakeKeySource(fake.key_set(key))),
        call_log=call_log,
        version="test123",
        fetch=FakeLauncher().get,
        post=FakeLauncher().post,
    )
    with TestClient(app, base_url="http://127.0.0.1") as test_client:
        yield test_client


def _headers(token=None, session=None):
    headers = {"Accept": ACCEPT, "Content-Type": "application/json"}
    if token:
        headers["Cf-Access-Jwt-Assertion"] = token
    if session:
        headers["Mcp-Session-Id"] = session
    return headers


def _message(response):
    """The JSON-RPC reply, from a JSON body or the first SSE data line."""
    if response.headers.get("content-type", "").startswith("application/json"):
        return response.json()
    for line in response.text.splitlines():
        if line.startswith("data:"):
            return json.loads(line[len("data:"):])
    raise AssertionError(f"no JSON-RPC message in {response.text!r}")


def _answer(result):
    """A tool call's object answer: mcp 2.3 nests it under ``result``, mcp 2.4 does not."""
    structured = result["structuredContent"]
    return structured["result"] if isinstance(structured.get("result"), dict) else structured


def _rpc(client, path, token, method, params=None, *, msg_id=1, session=None):
    body = {"jsonrpc": "2.0", "id": msg_id, "method": method, "params": params or {}}
    return client.post(path, headers=_headers(token, session), json=body)


def _open_session(client, path, token):
    response = _rpc(client, path, token, "initialize", {
        "protocolVersion": "2025-06-18",
        "capabilities": {},
        "clientInfo": {"name": "test", "version": "0"},
    })
    assert response.status_code == 200, response.text
    session = response.headers.get("mcp-session-id")
    client.post(
        path,
        headers=_headers(token, session),
        json={"jsonrpc": "2.0", "method": "notifications/initialized"},
    )
    return session


def _log_lines(call_log):
    if not call_log.path.exists():
        return []
    return [json.loads(line) for line in call_log.path.read_text(encoding="utf-8").splitlines()]


def test_tools_answer_over_mcp_with_a_valid_token(client, key, call_log):
    token = fake.sign(key)
    session = _open_session(client, "/claude/mcp", token)

    listed = _message(_rpc(client, "/claude/mcp", token, "tools/list", msg_id=2, session=session))
    by_name = {tool["name"]: tool for tool in listed["result"]["tools"]}
    assert {"ping", "echo_note"} <= set(by_name)
    assert by_name["ping"]["annotations"]["readOnlyHint"] is True
    assert by_name["echo_note"]["annotations"]["readOnlyHint"] is False

    pinged = _message(_rpc(
        client, "/claude/mcp", token, "tools/call",
        {"name": "ping", "arguments": {}}, msg_id=3, session=session,
    ))
    text = pinged["result"]["content"][0]["text"]
    assert text.startswith(PING_SENTENCE) and "test123" in text

    echoed = _message(_rpc(
        client, "/claude/mcp", token, "tools/call",
        {"name": "echo_note", "arguments": {"text": NOTE}}, msg_id=4, session=session,
    ))
    assert f"{len(NOTE)} characters" in echoed["result"]["content"][0]["text"]

    calls = [line for line in _log_lines(call_log) if line["tool"] != "-"]
    assert [(c["vendor"], c["tool"], c["verdict"]) for c in calls] == [
        ("claude", "ping", "ok"),
        ("claude", "echo_note", "ok"),
    ]
    assert calls[1]["text_length"] == len(NOTE)
    assert calls[1]["request"] == {"text": NOTE} and f"{len(NOTE)} characters" in calls[1]["response"]


def test_missing_token_is_401_and_reaches_no_tool(client, call_log):
    response = _rpc(client, "/claude/mcp", None, "tools/call", {"name": "ping", "arguments": {}})
    assert response.status_code == 401
    assert _log_lines(call_log)[-1]["verdict"] == "refused:no-token"


@pytest.mark.parametrize(
    "overrides, reason",
    [
        ({"expires_in": -600}, "expired"),
        ({"audience": ["another-app"]}, "wrong-audience"),
        ({"email": "someone@example.test"}, "not-owner"),
        ({"kid": "unknown-key"}, "unknown-key"),
    ],
)
def test_bad_token_is_403_and_reaches_no_tool(client, key, call_log, overrides, reason):
    response = _rpc(client, "/claude/mcp", fake.sign(key, **overrides), "tools/list")
    assert response.status_code == 403
    lines = _log_lines(call_log)
    assert lines[-1]["verdict"] == f"refused:{reason}"
    assert all(line["tool"] == "-" for line in lines)


def test_invalid_token_is_403(client):
    assert _rpc(client, "/claude/mcp", "garbage", "tools/list").status_code == 403


def test_switched_off_vendor_is_404(client, key):
    token = fake.sign(key)
    assert _rpc(client, "/chatgpt/mcp", token, "initialize").status_code == 404
    assert _rpc(client, "/gemini/mcp", token, "initialize").status_code == 404
    assert _open_session(client, "/grok/mcp", token)


def test_unknown_path_needs_a_token_before_it_is_404(client, key):
    assert client.get("/health").status_code == 401
    assert client.get("/health", headers=_headers(fake.sign(key))).status_code == 404

"""The write tools over MCP streamable HTTP, behind the Access gate, against a
fake launcher: the armed window, the rate limit, the read-back step, the wait
for a session's reply and the call log. Nothing calls Cloudflare, a vendor or
a real session."""

from __future__ import annotations

import anyio
import pytest
from starlette.testclient import TestClient

from app.webapp.voice_connector.server import build_vendor_server, create_app
from src.voice_connector.guard import armed
from src.voice_connector.guard.call_log import CallLog
from src.voice_connector.guard.guards import WRITES_PER_MINUTE
from src.voice_connector.standing.config import parse
from src.voice_connector.standing.notices import NoticeQueue
from tests import _access_tokens as fake
from tests._voice_launcher import CHIEF_SID, LANE_SID, FakeLauncher, Transcript, row
from tests.api.voice_connector.test_voice_connector_mcp import (
    _answer,
    _log_lines,
    _message,
    _open_session,
    _rpc,
)
from tests.unit.voice_connector.test_app_domains import FakeApp, source

#: One valid call per write tool; each would reach a launcher write route.
WRITE_CALLS = {
    "send_message": {"session": "chief", "text": "report the plan"},
    "message_chief": {"text": "report the plan"},
    "start_session": {"project": "demo"},
    "resume_session": {"project": "demo", "conversation": "1"},
    "start_chief": {},
    "new_conversation": {"skill": "sleep"},
    "resume_conversation": {"skill": "sleep"},
    "rename_session": {"session": "lane", "title": "Renamed"},
    "switch_model": {"session": "lane", "model": "opus"},
    "compact_session": {"session": "lane"},
    "stop_session": {"session": "lane"},
    "compact_and_quit": {"session": "lane"},
    "dispatch_issue": {"repo": "app-launcher", "number": 7, "mode": "start"},
    "file_issue": {"repo": "app-launcher", "title": "A title", "body": "A body"},
    "confirm_action": {"confirm_id": "deadbeef"},
    "answer_question": {"session": "lane", "choice": "1"},
    "answer_questions": {"session": "lane", "answers": [{"question": 1, "choice": "1"}]},
    "answer_plan": {"session": "lane", "option": "1"},
    "answer_permission": {"session": "lane", "answer": "allow"},
    "answer_chief": {"item": "1", "choice": "1"},
}


@pytest.fixture(scope="module")
def key():
    return fake.new_key()


@pytest.fixture
def launcher():
    f = FakeLauncher()
    f.sessions = [row(CHIEF_SID, label="chief", manual_title="Chief"), row(LANE_SID, manual_title="Lane")]
    f.apps = [{"id": "demo", "name": "demo", "kind": "claude-code"}]
    f.past = {"demo": [{"id": "11111111-2222-3333-4444-555555555555", "title": "Old", "updated_at": "2026-12-17"}]}
    f.skills = [{"id": "sleep", "name": "Sleep"}]
    f.answers["input"] = (200, {"reason": "ok", "submit_state": "confirmed"})

    def reply(path, body):
        # The session takes the message and ends its turn with a reply.
        if path.endswith("/input"):
            sid = path.split("/")[-2]
            f.transcripts.setdefault(sid, Transcript()).add("assistant", "The plan has two lanes.")
            for r in f.sessions:
                if r["session_id"] == sid:
                    r["board_status"] = "idle-finished"

    f.on_write = reply
    return f


@pytest.fixture
def armed_path(tmp_path):
    return tmp_path / "armed.json"


@pytest.fixture
def call_log(tmp_path):
    return CallLog(tmp_path / "voice-connector.log")


@pytest.fixture
def client(key, call_log, launcher, armed_path):
    cfg = parse({
        "enabled": True, "port": 1, "vendors": {"grok": True, "claude": True},
        "access_team_domain": fake.TEAM_DOMAIN, "access_audience": fake.AUDIENCE, "owner_email": fake.OWNER,
    })
    app = create_app(cfg, verifier=fake.verifier(fake.FakeKeySource(fake.key_set(key))),
                     call_log=call_log, version="test123", fetch=launcher.get, post=launcher.post,
                     armed_path=armed_path)
    with TestClient(app, base_url="http://127.0.0.1") as test_client:
        yield test_client


class Session:
    def __init__(self, client, key, vendor="grok"):
        self.client, self.path, self.token = client, f"/{vendor}/mcp", fake.sign(key)
        self.session = _open_session(client, self.path, self.token)
        self.next_id = 10

    def call(self, name, arguments):
        self.next_id += 1
        reply = _message(_rpc(self.client, self.path, self.token, "tools/call",
                              {"name": name, "arguments": arguments}, msg_id=self.next_id, session=self.session))
        return reply["result"]


def _text(result):
    return result["content"][0]["text"]


def _result(result):
    assert result.get("isError") is not True, _text(result)
    return _answer(result)


def test_the_write_tools_are_listed_as_writes(client, key):
    s = Session(client, key)
    listed = _message(_rpc(client, s.path, s.token, "tools/list", msg_id=2, session=s.session))
    tools = {t["name"]: t for t in listed["result"]["tools"]}
    assert set(WRITE_CALLS) <= set(tools)
    for name in WRITE_CALLS:
        assert tools[name]["annotations"]["readOnlyHint"] is False, name
    assert "call wait_for_reply" in tools["send_message"]["description"]
    assert "arm" not in " ".join(tools)


def test_no_registered_tool_is_marked_destructive(call_log, launcher):
    # With a domain and an update kind on, so the conditional tools are listed too.
    server = build_vendor_server("claude", call_log, "test123", launcher.get, launcher.post,
                                 domains={"home": source(FakeApp([]))}, notice_queue=NoticeQueue())
    tools = {t.name: t for t in anyio.run(server.list_tools)}
    assert set(WRITE_CALLS) | {"remember", "forget", "home_run_action", "get_updates"} <= set(tools)
    for name, tool in tools.items():
        hints = tool.annotations
        # An unset destructive hint on a write reads as destructive to a client.
        assert hints.read_only_hint or hints.destructive_hint is False, name
        assert hints.destructive_hint is not True, name


@pytest.mark.parametrize("tool", sorted(WRITE_CALLS))
def test_not_armed_every_write_answers_not_armed_and_writes_nothing(client, key, launcher, call_log, tool):
    result = Session(client, key).call(tool, WRITE_CALLS[tool])
    assert result["isError"] is True and _text(result).endswith(armed.NOT_ARMED)
    assert launcher.writes == []
    assert _log_lines(call_log)[-1]["verdict"] == "not-armed"


def test_armed_the_same_call_goes_through_and_disarm_ends_it(client, key, launcher, armed_path, call_log):
    armed.arm(armed_path)
    s = Session(client, key)
    sent = _result(s.call("send_message", WRITE_CALLS["send_message"]))
    assert sent["delivery"] == "delivered" and len(launcher.writes) == 1
    line = _log_lines(call_log)[-1]
    assert (line["tool"], line["action"], line["verdict"], line["session"]) == (
        "send_message", "send_message", "delivered", CHIEF_SID[:8])
    assert line["text_length"] == len("report the plan")

    armed.disarm(armed_path)
    refused = s.call("send_message", WRITE_CALLS["send_message"])
    assert refused["isError"] is True and len(launcher.writes) == 1


def test_a_delivered_message_answers_at_once_and_the_next_wait_brings_the_reply(
        client, key, launcher, armed_path, call_log):
    armed.arm(armed_path)
    s = Session(client, key)
    sent = _result(s.call("send_message", {"session": "chief", "text": "report the plan"}))
    assert sent["delivery"] == "delivered" and "reply" not in sent
    assert "_target" not in sent and "_wait_from" not in sent
    line = _log_lines(call_log)[-1]
    assert line["request"] == {"session": "chief", "text": "report the plan"}
    assert line["response"]["delivery"] == "delivered"
    reply = _result(s.call("wait_for_reply", {"session": "chief"}))
    assert reply["text"] == "The plan has two lanes." and reply["timed_out"] is False


def test_message_chief_is_send_message_to_chief(client, key, launcher, armed_path, call_log):
    armed.arm(armed_path)
    s = Session(client, key)
    _result(s.call("send_message", WRITE_CALLS["send_message"]))
    _result(s.call("message_chief", WRITE_CALLS["message_chief"]))
    assert len(launcher.writes) == 2 and launcher.writes[0] == launcher.writes[1]
    line = _log_lines(call_log)[-1]
    assert (line["tool"], line["action"], line["session"]) == ("message_chief", "message_chief", CHIEF_SID[:8])

    launcher.sessions = launcher.sessions[1:]
    refused = s.call("message_chief", WRITE_CALLS["message_chief"])
    assert refused["isError"] is True and "chief is not running" in _text(refused)
    assert len(launcher.writes) == 2


def test_a_queued_message_says_queued(client, key, launcher, armed_path, call_log):
    armed.arm(armed_path)
    launcher.answers["input"] = (202, {"reason": "deferred"})
    launcher.on_write = None
    sent = _result(Session(client, key).call("send_message", {"session": "chief", "text": "report the plan"}))
    assert sent["delivery"] == "queued" and "reply" not in sent
    assert _log_lines(call_log)[-1]["request"]["text"] == "report the plan"


def test_a_refused_write_logs_what_was_asked_and_what_was_said(client, key, launcher, armed_path, call_log):
    result = Session(client, key).call("send_message", {"session": "lane", "text": "report the plan"})
    assert result["isError"] is True
    line = _log_lines(call_log)[-1]
    assert line["request"]["text"] == "report the plan" and line["response"] == armed.NOT_ARMED


def test_status_speaks_the_time_left(client, key, armed_path):
    s = Session(client, key)
    assert _result(s.call("status", {}))["writes"] == "not armed"
    armed.arm(armed_path)
    status = _result(s.call("status", {}))
    assert status["writes"].startswith("armed for 11 hours") or status["writes"] == "armed for 12 hours"


def test_the_21st_write_in_a_minute_is_slowed_down(client, key, launcher, armed_path, call_log):
    armed.arm(armed_path)
    s = Session(client, key)
    for _ in range(WRITES_PER_MINUTE):
        _result(s.call("start_chief", {}))
    over = s.call("start_chief", {})
    assert over["isError"] is True and "Slow down" in _text(over)
    assert len(launcher.writes) == WRITES_PER_MINUTE
    assert _log_lines(call_log)[-1]["verdict"] == "rate-limited"
    # Another vendor has its own count.
    _result(Session(client, key, "claude").call("start_chief", {}))


def test_stop_waits_for_confirm_action_from_the_same_vendor(client, key, launcher, armed_path, call_log):
    armed.arm(armed_path)
    s = Session(client, key)
    held = _result(s.call("stop_session", {"session": "lane"}))
    assert launcher.writes == [] and held["confirm_id"] and "Nothing has happened yet" in held["message"]

    other = Session(client, key, "claude").call("confirm_action", {"confirm_id": held["confirm_id"]})
    assert other["isError"] is True and launcher.writes == []

    done = _result(s.call("confirm_action", {"confirm_id": held["confirm_id"]}))
    assert launcher.writes == [(f"/api/claude-code/sessions/{LANE_SID}/stop", {"mode": "quit"})]
    assert done["session"] == LANE_SID[:8]
    line = _log_lines(call_log)[-1]
    assert (line["tool"], line["action"]) == ("confirm_action", "stop_session")

    again = s.call("confirm_action", {"confirm_id": held["confirm_id"]})
    assert again["isError"] is True and "already used" in _text(again) and len(launcher.writes) == 1


def test_compact_and_quit_waits_for_confirm_action(client, key, launcher, armed_path, call_log):
    armed.arm(armed_path)
    s = Session(client, key)
    held = _result(s.call("compact_and_quit", {"session": "lane"}))
    assert launcher.writes == [] and "can be resumed" in held["summary"]

    done = _result(s.call("confirm_action", {"confirm_id": held["confirm_id"]}))
    assert launcher.writes == [(f"/api/claude-code/sessions/{LANE_SID}/compact-and-quit", {})]
    assert done["session"] == LANE_SID[:8]
    line = _log_lines(call_log)[-1]
    assert (line["tool"], line["action"]) == ("confirm_action", "compact_and_quit")


def test_a_yolo_dispatch_is_held_and_a_start_is_not(client, key, launcher, armed_path):
    armed.arm(armed_path)
    s = Session(client, key)
    _result(s.call("dispatch_issue", {"repo": "app-launcher", "number": 7, "mode": "start"}))
    assert len(launcher.writes) == 1
    held = _result(s.call("dispatch_issue", {"repo": "app-launcher", "number": 8, "mode": "yolo"}))
    assert len(launcher.writes) == 1 and "yolo" in held["summary"]
    _result(s.call("confirm_action", {"confirm_id": held["confirm_id"]}))
    assert launcher.writes[-1] == ("/api/board/issues/start", {"repo": "app-launcher", "number": 8, "mode": "yolo"})


def test_a_refusal_is_logged_with_its_class(client, key, launcher, armed_path, call_log):
    armed.arm(armed_path)
    result = Session(client, key).call("send_message", {"session": "lane", "text": "delete the stale branches"})
    assert result["isError"] is True and launcher.writes == []
    assert _log_lines(call_log)[-1]["verdict"] == "refused:destructive"


def test_past_conversations_are_a_read_and_need_no_arming(client, key, launcher):
    launcher.sessions = []
    listed = _result(Session(client, key).call("list_past_conversations", {"project": "demo"}))
    assert listed["conversations"][0]["title"] == "Old" and launcher.writes == []


def test_an_answer_is_read_back_then_confirmed_once_and_logged_with_its_text(
        client, key, launcher, armed_path, call_log):
    armed.arm(armed_path)
    launcher.transcripts[LANE_SID] = t = Transcript()
    t.add("tool_call", "", name="AskUserQuestion", call_id="toolu_9", result=None, questions=[
        {"question": "Which branch?", "multiSelect": False, "options": [{"label": "main"}, {"label": "dev"}]}])
    s = Session(client, key)
    held = _result(s.call("answer_question", {"session": "lane", "text": "the release branch"}))
    assert launcher.writes == [] and "Lane" in held["summary"] and "the release branch" in held["summary"]
    _result(s.call("confirm_action", {"confirm_id": held["confirm_id"]}))
    assert launcher.writes == [(f"/api/claude-code/sessions/{LANE_SID}/answer",
                                {"tool_use_id": "toolu_9", "answers": [{"text": "the release branch"}]})]
    again = s.call("confirm_action", {"confirm_id": held["confirm_id"]})
    assert again["isError"] is True and len(launcher.writes) == 1
    lines = _log_lines(call_log)
    assert [(x["tool"], x["action"], x["verdict"]) for x in lines[-3:]] == [
        ("answer_question", "answer_question", "held"),
        ("confirm_action", "answer_question", "unconfirmed"),
        ("confirm_action", "confirm_action", "refused")]
    assert lines[-3]["request"]["text"] == "the release branch"
    assert "the release branch" in lines[-3]["response"]["summary"]

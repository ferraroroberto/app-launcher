"""The write tools' bodies against a fake launcher: what each sends, how each
launcher answer is spoken, and what is never sent."""

from __future__ import annotations

import threading
import time
from dataclasses import replace
from types import SimpleNamespace

import anyio
import pytest

from app.webapp.voice_connector import write_tools
from src.voice_connector.answers import VoiceToolError
from src.voice_connector.guard.guards import Refused, tag_line
from src.voice_connector.launcher import LauncherError, WriteOutcomeUnknown
from src.voice_connector.tooling import board_writes, reading, starting, steering
from tests._voice_launcher import CHIEF_SID, LANE_SID, FakeLauncher, Transcript, row

PROJECT = {"id": "demo", "name": "demo", "kind": "claude-code"}
PAST = [
    {"id": "11111111-2222-3333-4444-555555555555", "title": "Fix the login bug", "updated_at": "2026-12-17T10:00:00+00:00"},
    {"id": "66666666-7777-8888-9999-000000000000", "title": "Draft the release notes", "updated_at": "2026-12-16T10:00:00+00:00"},
]


@pytest.fixture
def launcher():
    f = FakeLauncher()
    f.sessions = [row(CHIEF_SID, label="chief", manual_title="Chief"), row(LANE_SID, manual_title="Lane")]
    f.apps = [PROJECT, {"id": "notes", "name": "notes", "kind": "webapp"}]
    f.past = {"demo": list(PAST)}
    f.skills = [{"id": "sleep", "name": "Sleep"}]
    f.conversations = {"sleep": [
        {"title": "Late night", "path": "sleep/c1.md", "revision": "r1", "agent": "claude",
         "sid": "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee", "resumable": True},
        {"title": "Read only", "path": "sleep/c2.md", "revision": "r2", "agent": "claude",
         "sid": "", "resumable": False},
    ]}
    return f


def _input_writes(f):
    return [body for path, body in f.writes if path.endswith("/input")]


# ---------------------------------------------------------------- send_message

def test_the_sender_tag_comes_first(launcher):
    launcher.answers["input"] = (200, {"reason": "ok", "submit_state": "confirmed"})
    answer = steering.send_message(launcher.get, launcher.post, "grok", "chief", "report the plan")
    (body,) = _input_writes(launcher)
    assert body["data"].splitlines()[0] == tag_line("grok")
    assert body["data"].endswith("report the plan") and body["submit"] is True
    assert launcher.writes[0][0] == f"/api/claude-code/sessions/{CHIEF_SID}/input"
    assert answer["delivery"] == "delivered"


def test_a_send_asks_the_launcher_to_wait_for_a_booting_session(launcher):
    launcher.answers["input"] = (200, {"reason": "ok", "turn_started": True})
    steering.send_message(launcher.get, launcher.post, "grok", "lane", "start on the task")
    (body,) = _input_writes(launcher)
    assert body["await_ready"] is True and body["submit"] is True


def test_a_turn_that_never_started_is_spoken_as_in_the_box(launcher):
    launcher.answers["input"] = (200, {"reason": "not_started", "composer_dirty": True})
    answer = steering.send_message(launcher.get, launcher.post, "grok", "lane", "start on the task")
    assert answer["delivery"] == "unconfirmed" and answer["verdict"] == "not_started"
    assert "input box" in answer["message"] and "did not start" in answer["message"]
    assert len(_input_writes(launcher)) == 1


@pytest.mark.parametrize("status, body, delivery", [
    (200, {"reason": "ok"}, "delivered"),
    (202, {"reason": "deferred"}, "queued"),
    (200, {"reason": "unverified"}, "unconfirmed"),
])
def test_each_success_reason_is_mapped(launcher, status, body, delivery):
    launcher.answers["input"] = (status, body)
    assert steering.send_message(launcher.get, launcher.post, "grok", "lane", "hi")["delivery"] == delivery


@pytest.mark.parametrize("status, detail, reason, words", [
    (502, "session x never echoed the input after 900ms", "not_ingested", "never showed the message"),
    (409, "session x not accepting input (exited)", "dropped", "had already exited"),
    (502, "session x console input failed: nope", "console_failed", "console window failed"),
    (409, "session x is still clearing a discarded message from its input box", "discard_pending",
     "still clearing"),
])
def test_each_failure_reason_has_its_own_sentence(launcher, status, detail, reason, words):
    launcher.answers["input"] = LauncherError(status, detail)
    answer = steering.send_message(launcher.get, launcher.post, "grok", "lane", "hi")
    assert answer["delivery"] == "failed" and answer["verdict"] == f"failed:{reason}"
    assert words in answer["message"]


@pytest.mark.parametrize("failure", [
    LauncherError(502, "session x never echoed the input"),
    WriteOutcomeUnknown("read timed out"),
])
def test_a_send_is_never_made_twice(launcher, failure):
    launcher.answers["input"] = failure
    answer = steering.send_message(launcher.get, launcher.post, "grok", "lane", "carry on")
    assert len(_input_writes(launcher)) == 1
    assert answer["delivery"] in ("failed", "unconfirmed")


# security-exempt: a made-up value that this test expects to be refused or masked
@pytest.mark.parametrize("text, kind", [("token=abcdefgh12345678", "secret"), ("force push it", "destructive")])
def test_a_refused_text_sends_nothing(launcher, text, kind):
    with pytest.raises(Refused) as caught:
        steering.send_message(launcher.get, launcher.post, "grok", "lane", text)
    assert caught.value.kind == kind and launcher.writes == []


def test_an_ended_session_is_spoken(launcher):
    launcher.answers["input"] = LauncherError(404, "unknown session")
    with pytest.raises(VoiceToolError, match="ended"):
        steering.send_message(launcher.get, launcher.post, "grok", "lane", "hi")


# ---------------------------------------------------------------- stop, rename, model

def test_stop_only_ever_sends_quit(launcher):
    plan = steering.stop_summary(launcher.get, "lane")
    assert launcher.writes == [] and "can be resumed" in plan["summary"]
    steering.stop_session(launcher.post, **plan["arguments"])
    assert launcher.writes == [(f"/api/claude-code/sessions/{LANE_SID}/stop", {"mode": "quit"})]


def test_compact_and_quit_asks_only_the_one_route(launcher):
    plan = steering.compact_and_quit_summary(launcher.get, "lane")
    assert launcher.writes == [] and "compacts, then quits" in plan["summary"]
    answer = steering.compact_and_quit(launcher.post, **plan["arguments"])
    assert launcher.writes == [(f"/api/claude-code/sessions/{LANE_SID}/compact-and-quit", {})]
    assert answer["delivery"] == "delivered"


@pytest.mark.parametrize("status, detail, words", [
    (409, "The chief's session is not quit from here.", "chief's session is not quit"),
    (409, "A Telegram session is not quit from here.", "Telegram session is not quit"),
    (409, "A detached session cannot be quit gracefully.", "detached session cannot"),
    (409, "No transcript found, so the finish could not be seen. Nothing was sent.", "No transcript found"),
    (409, "Already compacting.", "Already compacting"),
    (502, "/compact is in the input box but Enter was never sent.", "Enter was never sent"),
    (409, "session x not accepting input (exited)", "had already exited"),
    (404, "session_not_found", "ended"),
    (503, "session_host_unreachable", "Nothing was done"),
])
def test_compact_and_quit_speaks_a_refusal_and_never_stops(launcher, status, detail, words):
    launcher.answers["compact-and-quit"] = LauncherError(status, detail)
    with pytest.raises(VoiceToolError, match=words):
        steering.compact_and_quit(launcher.post, LANE_SID, LANE_SID[:8], "Lane")
    assert [path.rsplit("/", 1)[-1] for path, _ in launcher.writes] == ["compact-and-quit"]


def test_compact_and_quit_with_no_answer_is_unconfirmed_and_not_resent(launcher):
    launcher.answers["compact-and-quit"] = WriteOutcomeUnknown("read timed out")
    answer = steering.compact_and_quit(launcher.post, LANE_SID, LANE_SID[:8], "Lane")
    assert answer["delivery"] == "unconfirmed" and len(launcher.writes) == 1


def test_rename_and_model_use_the_session_routes(launcher):
    steering.rename_session(launcher.get, launcher.post, "lane", "  New   name ")
    launcher.answers["model"] = (200, {"ok": True, "job": {"state": "received"}})
    answer = steering.switch_model(launcher.get, launcher.post, "lane", "Opus")
    (rename, model) = launcher.writes
    assert rename == (f"/api/claude-code/sessions/{LANE_SID}/rename", {"title": "New name"})
    assert model[1]["model"] == "opus" and model[1]["key"].startswith("voice-")
    assert "Switching" in answer["message"]


# ---------------------------------------------------------------- compact

def test_compact_posts_the_bare_command(launcher):
    launcher.answers["input"] = (200, {"reason": "ok", "submit_state": "confirmed"})
    answer = steering.compact_session(launcher.get, launcher.post, "lane")
    assert launcher.writes == [(f"/api/claude-code/sessions/{LANE_SID}/input",
                                {"data": "/compact", "submit": True})]
    assert answer["delivery"] == "delivered"


@pytest.mark.parametrize("reply, delivery, verdict", [
    ((202, {"reason": "deferred", "submit_state": "pending"}), "queued", "queued"),
    ((200, {"reason": "unverified", "submit_state": "unconfirmed"}), "unconfirmed", "unconfirmed"),
    ((200, {"reason": "defer_failed", "submit_state": "not_submitted"}), "failed", "failed:not_submitted"),
    (LauncherError(409, "session x not accepting input (exited)"), "failed", "failed:dropped"),
    (WriteOutcomeUnknown("read timed out"), "unconfirmed", "unconfirmed"),
])
def test_compact_reports_the_verdict_and_never_resends(launcher, reply, delivery, verdict):
    launcher.answers["input"] = reply
    answer = steering.compact_session(launcher.get, launcher.post, "lane")
    assert (answer["delivery"], answer["verdict"]) == (delivery, verdict)
    assert len(_input_writes(launcher)) == 1


def test_compact_refuses_a_session_that_is_not_claude(launcher):
    launcher.sessions = [row(LANE_SID, manual_title="Lane", agent="codex")]
    with pytest.raises(VoiceToolError, match="not a Claude session"):
        steering.compact_session(launcher.get, launcher.post, "lane")
    assert launcher.writes == []


def test_compact_refuses_a_session_whose_send_is_refused(launcher, monkeypatch):
    launcher.sessions = [row(LANE_SID, manual_title="Lane", kind="remote")]
    monkeypatch.setitem(steering.AGENTS, "claude", replace(steering.AGENTS["claude"], console_input=False))
    with pytest.raises(VoiceToolError, match="takes no typed messages"):
        steering.compact_session(launcher.get, launcher.post, "lane")
    assert launcher.writes == []


# ---------------------------------------------------------------- start and resume

def test_start_session_never_passes_ignore_behind_and_reports_behind(launcher):
    launcher.answers["launch"] = LauncherError(409, "demo: main is 3 commits behind origin/main")
    with pytest.raises(VoiceToolError, match="behind its remote"):
        starting.start_session(launcher.get, launcher.post, "Demo", "codex", "gpt-5", "high")
    ((path, body),) = launcher.writes
    assert path == "/api/apps/demo/launch"
    assert body == {"mode": "pty", "agent": "codex", "model": "codex:gpt-5", "effort": "high"}
    assert "ignore_behind" not in body


def test_a_model_the_agent_cannot_run_is_spoken(launcher):
    launcher.answers["launch"] = LauncherError(400, "Grok takes no per-launch model")
    with pytest.raises(VoiceToolError, match="model is not valid"):
        starting.start_session(launcher.get, launcher.post, "demo", "grok", "fast")


def test_only_coding_rows_are_projects(launcher):
    with pytest.raises(VoiceToolError, match="No project is called notes"):
        starting.start_session(launcher.get, launcher.post, "notes")


def test_past_conversations_need_no_live_session(launcher):
    launcher.sessions = []
    answer = starting.list_past_conversations(launcher.get, "demo")
    assert [c["title"] for c in answer["conversations"]] == ["Fix the login bug", "Draft the release notes"]
    assert answer["conversations"][0]["number"] == 1
    assert "id" not in answer["conversations"][0]
    assert launcher.writes == []


def test_no_past_conversations_is_a_plain_sentence(launcher):
    launcher.past["demo"] = []
    assert starting.list_past_conversations(launcher.get, "demo")["message"] == "demo has no past conversations."


@pytest.mark.parametrize("ref", ["2", "draft the release notes", "release notes"])
def test_resume_session_starts_on_the_named_conversation(launcher, ref):
    launcher.answers["launch"] = (200, {"session": {"session_id": "abcdef0123456789"}})
    answer = starting.resume_session(launcher.get, launcher.post, "demo", ref)
    assert launcher.writes == [("/api/apps/demo/launch",
                                {"mode": "pty", "agent": "claude", "resume_id": PAST[1]["id"]})]
    assert answer["session"] == "abcdef01"


def test_resume_session_reports_a_conversation_gone_since_listed(launcher):
    launcher.answers["launch"] = LauncherError(409, "That conversation is no longer offered for this project: x")
    with pytest.raises(VoiceToolError, match="changed since it was listed"):
        starting.resume_session(launcher.get, launcher.post, "demo", "1")


def test_start_chief_keeps_a_live_chief(launcher):
    launcher.answers["ensure"] = (200, {"session_id": CHIEF_SID, "spawned": False})
    answer = starting.start_chief(launcher.post)
    assert launcher.writes == [("/api/board/chief/ensure", {"resume": True})]
    assert "already running" in answer["message"]


def test_new_conversation_launches_the_skill(launcher):
    starting.new_conversation(launcher.get, launcher.post, "sleep", "sonnet")
    assert launcher.writes == [("/api/skill-repo/skills/sleep/launch",
                                {"mode": "pty", "model": "claude:sonnet"})]


def test_resume_conversation_passes_identity_and_revision(launcher):
    launcher.answers["launch"] = (200, {"session": {"session_id": "1234567890ab"}})
    starting.resume_conversation(launcher.get, launcher.post, "Sleep", "late night")
    ((path, body),) = launcher.writes
    assert path == "/api/skill-repo/skills/sleep/conversations/launch"
    assert body["capture"] == {"path": "sleep/c1.md", "revision": "r1", "agent": "claude",
                               "sid": "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"}
    assert body["action"] == "resume" and body["keep_model"] is True and body["open_if_running"] is True


def test_resume_conversation_speaks_the_launchers_mismatch(launcher):
    launcher.answers["launch"] = LauncherError(409, "Capture changed or source identity does not match; refresh history.")
    with pytest.raises(VoiceToolError, match="changed since it was listed"):
        starting.resume_conversation(launcher.get, launcher.post, "sleep", "1")


def test_resume_conversation_says_an_open_one_is_already_open(launcher):
    launcher.answers["resume-latest"] = (200, {"conversation_action": "open",
                                               "session": {"session_id": "feedbeef0000"}})
    answer = starting.resume_conversation(launcher.get, launcher.post, "sleep")
    assert launcher.writes == [
        ("/api/skill-repo/skills/sleep/conversations/resume-latest", {"mode": "pty"})]
    assert answer["already_open"] is True and "already open" in answer["message"]


def test_a_read_only_conversation_is_not_resumed(launcher):
    with pytest.raises(VoiceToolError, match="cannot be resumed"):
        starting.resume_conversation(launcher.get, launcher.post, "sleep", "read only")
    assert launcher.writes == []


# ---------------------------------------------------------------- board

def test_dispatch_and_file_use_the_board_routes(launcher):
    args = board_writes.dispatch_args("app-launcher", "#42", "START")
    board_writes.dispatch_issue(launcher.post, **args)
    launcher.answers["file"] = (200, {"repo": "app-launcher", "url": "https://github.com/o/app-launcher/issues/77"})
    answer = board_writes.file_issue(launcher.post, "app-launcher", "A title", "A body")
    assert launcher.writes == [
        ("/api/board/issues/start", {"repo": "app-launcher", "number": 42, "mode": "start"}),
        ("/api/board/issues/file", {"repo": "app-launcher", "title": "A title", "body": "A body"}),
    ]
    assert answer["number"] == 77


def test_a_bad_dispatch_mode_is_refused():
    with pytest.raises(VoiceToolError, match="start or yolo"):
        board_writes.dispatch_args("app-launcher", 1, "ship")


def test_an_issue_carrying_a_secret_is_not_filed(launcher):
    with pytest.raises(Refused):
        # security-exempt: a made-up value that this test expects to be refused or masked
        board_writes.file_issue(launcher.post, "app-launcher", "key", "api_key=abcdefgh12345678")
    assert launcher.writes == []


def test_an_unreachable_launcher_sends_nothing_and_says_so(launcher):
    launcher.down = True
    with pytest.raises(VoiceToolError, match="not reachable"):
        starting.start_chief(launcher.post)


# ---------------------------------------------------------------- every conversation

def _many_past(n):
    return [{"id": f"{i:08d}-0000-0000-0000-000000000000", "title": f"Topic {i}",
             "updated_at": "2026-12-01"} for i in range(1, n + 1)]


def test_past_conversations_page_past_the_newest_fifteen_and_keep_their_numbers(launcher):
    launcher.past["demo"] = _many_past(43)
    first = starting.list_past_conversations(launcher.get, "demo")
    assert len(first["conversations"]) == 15 and (first["page"], first["pages"], first["total"]) == (1, 3, 43)
    assert "page 2" in first["message"]
    last = starting.list_past_conversations(launcher.get, "demo", 3)
    assert [c["number"] for c in last["conversations"]] == [31, 32, 33, 34, 35, 36, 37, 38, 39, 40, 41, 42, 43]
    found = starting.list_past_conversations(launcher.get, "demo", 1, "topic 40")
    assert [(c["number"], c["title"]) for c in found["conversations"]] == [(40, "Topic 40")]
    with pytest.raises(VoiceToolError, match="only 3 pages"):
        starting.list_past_conversations(launcher.get, "demo", 4)


def test_resume_session_reaches_a_conversation_older_than_the_newest_fifteen(launcher):
    launcher.past["demo"] = _many_past(43)
    starting.resume_session(launcher.get, launcher.post, "demo", "40")
    starting.resume_session(launcher.get, launcher.post, "demo", "Topic 41")
    assert [body["resume_id"] for _path, body in launcher.writes] == [
        "00000040-0000-0000-0000-000000000000", "00000041-0000-0000-0000-000000000000"]


def test_resume_conversation_reaches_any_life_os_conversation(launcher):
    launcher.conversations["sleep"] = [
        {"title": f"Night {i}", "path": f"sleep/c{i}.md", "revision": f"r{i}", "agent": "claude",
         "sid": f"{i:08d}-bbbb-cccc-dddd-eeeeeeeeeeee", "resumable": True} for i in range(1, 44)]
    from src.voice_connector.tooling import life_os
    listed = life_os.list_conversations(launcher.get, "sleep", 3, None)
    assert listed["conversations"][-1] == {**listed["conversations"][-1], "number": 43, "title": "Night 43"}
    starting.resume_conversation(launcher.get, launcher.post, "sleep", "31")
    ((_path, body),) = launcher.writes
    assert body["capture"]["path"] == "sleep/c31.md"


# ------------------------------------------------- steps pushed as progress


class _McpCtx:
    """The slice of an MCP tool context the wait reads: the request's ``_meta``
    and a recorder for pushed progress."""

    def __init__(self, meta=None):
        self.request_context = SimpleNamespace(meta=meta, request=None)
        self.pushed = []

    async def report_progress(self, progress, total=None, message=None):
        self.pushed.append((progress, message))


def test_steps_are_pushed_as_progress_only_when_the_call_asked_for_it():
    asked = _McpCtx({"progress_token": "tok"})
    push = write_tools.step_reporter(asked, "grok", "wait_for_reply")
    anyio.run(push, "Run the unit suite", 1)
    assert asked.pushed == [(1, "Run the unit suite")]
    assert write_tools.step_reporter(_McpCtx({}), "grok", "x") is None
    assert write_tools.step_reporter(_McpCtx(None), "grok", "x") is None


# ------------------------------------------------- a send answers on delivery


class _Log:
    def __init__(self):
        self.lines = []

    def record(self, **fields):
        self.lines.append(fields)


class _FakeClock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now


def _armed_ctx(launcher, monkeypatch, **fields):
    monkeypatch.setattr(write_tools.armed, "seconds_left", lambda path=None: 60)
    return write_tools.WriteContext(vendor="grok", call_log=_Log(), fetch=launcher.get, post=launcher.post,
                                    rate=write_tools.RateLimit(), **fields)


def test_a_delivered_send_answers_without_waiting_for_the_reply(launcher, monkeypatch):
    """The session is still working on the message; the send answers all the same."""
    clock = _FakeClock()
    ctx = _armed_ctx(launcher, monkeypatch, clock=clock)
    launcher.answers["input"] = (200, {"reason": "ok", "turn_started": True})
    launcher.sessions[1]["board_status"] = "working"
    launcher.on_write = lambda path, body: setattr(clock, "now", clock.now + 3)
    answer = anyio.run(write_tools.send_and_answer, ctx, "lane", "carry on")
    assert answer["delivery"] == "delivered" and "reply" not in answer and clock.now == 3
    assert answer["message"].endswith(steering.HEAR_THE_REPLY) and "wait_for_reply" in steering.HEAR_THE_REPLY
    assert not {steering.TARGET, steering.WAIT_FROM} & set(answer)


def test_the_wait_after_a_send_hears_a_reply_written_between_the_two_calls(launcher, monkeypatch):
    launcher.answers["input"] = (200, {"reason": "ok", "turn_started": True})
    history = launcher.transcripts.setdefault(LANE_SID, Transcript())
    history.add("assistant", "An older reply.")
    launcher.sessions[1]["board_status"] = "idle-finished"
    launcher.on_write = lambda path, body: history.add("assistant", "Done.")
    ctx = _armed_ctx(launcher, monkeypatch)
    # A point left by an earlier wait would replay what came before this message.
    ctx.resume.keep(LANE_SID, reading.make_cursor(history.log_id, 0), ctx.clock())
    anyio.run(write_tools.send_and_answer, ctx, "lane", "carry on")

    async def wait():
        return await reading.wait_for_reply(launcher.get, "lane", 5, resume=ctx.resume)

    reply = anyio.run(wait)
    assert reply["text"] == "Done." and reply["timed_out"] is False


@pytest.mark.parametrize("answer_with, delivery, verdict", [
    (LauncherError(502, "the composer never echoed the text"), "failed", "failed:not_ingested"),
    ((202, {"reason": "deferred"}), "queued", "queued"),
    ((200, {"reason": "not_started"}), "unconfirmed", "not_started"),
])
def test_a_send_that_was_not_delivered_never_says_it_was(launcher, monkeypatch, answer_with, delivery, verdict):
    launcher.answers["input"] = answer_with
    ctx = _armed_ctx(launcher, monkeypatch)
    answer = anyio.run(write_tools.send_and_answer, ctx, "lane", "carry on")
    assert answer["delivery"] == delivery and steering.HEAR_THE_REPLY not in answer["message"]
    assert ctx.call_log.lines[-1]["verdict"] == verdict and ctx.resume.peek(LANE_SID, ctx.clock()) is None


def test_a_send_stuck_in_the_boot_wait_answers_and_logs_its_outcome_later(launcher, monkeypatch):
    monkeypatch.setattr(write_tools, "CALL_BUDGET_S", 0.2)
    ctx = _armed_ctx(launcher, monkeypatch)
    launcher.answers["input"] = (200, {"reason": "ok", "turn_started": True})
    release = threading.Event()
    launcher.on_write = lambda path, body: release.wait(10)
    began = time.monotonic()
    answer = anyio.run(write_tools.send_and_answer, ctx, "lane", "carry on")
    assert time.monotonic() - began < 2 and answer["delivery"] == steering.PENDING
    assert "Do not send it again" in answer["message"] and "wait_for_reply" in answer["message"]
    release.set()
    deadline = time.monotonic() + 5
    while len(ctx.call_log.lines) < 2 and time.monotonic() < deadline:
        time.sleep(0.01)
    first, late = ctx.call_log.lines
    assert first["verdict"] == "pending" and late["verdict"] == "late:delivered"
    assert len(_input_writes(launcher)) == 1 and ctx.resume.peek(LANE_SID, ctx.clock()) is not None

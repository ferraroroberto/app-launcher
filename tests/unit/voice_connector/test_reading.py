"""``read_output`` and ``wait_for_reply`` against a fake launcher: the cursor
returns only newer assistant text, a replaced history answers ``reset``, long
text is cut with ``truncated``, and the wait ends on the turn, the timeout or
the caller going away."""

from __future__ import annotations

import time
from datetime import datetime, timezone

import anyio
import pytest

from src.voice_connector.answers import SESSION_ENDED, VoiceToolError
from src.voice_connector.standing import config as vc_config
from src.voice_connector.standing import pacing
from src.voice_connector.standing.config import REPLY_TIMEOUT_MAX_S
from src.voice_connector.standing.pacing import Pacing
from src.voice_connector.standing.steps import StepLog
from src.voice_connector.tooling import reading
from src.webapp_config import WebappConfig
from tests._voice_launcher import LANE_SID, FakeLauncher, Transcript, card, row


@pytest.fixture
def launcher():
    fake = FakeLauncher()
    fake.sessions = [row(LANE_SID, manual_title="Lane", board_status="idle")]
    fake.cards = [card(LANE_SID, "idle")]
    t = Transcript()
    t.add("user", "Please build it")
    t.add("thinking", "hmm")
    t.add("assistant", "First reply")
    t.add("tool_call", "Bash ls")
    t.add("assistant", "Done building")
    fake.transcripts[LANE_SID] = t
    return fake


def test_without_a_cursor_the_last_reply(launcher):
    answer = reading.read_output(launcher.get, "Lane")
    t = launcher.transcripts[LANE_SID]
    assert answer == {"session": LANE_SID[:8], "name": "Lane", "text": "Done building", "truncated": False,
                      "times": [None], "cursor": f"v1.{t.log_id}.{t.size}"}


def test_a_cursor_returns_only_newer_assistant_text(launcher):
    cursor = reading.read_output(launcher.get, "Lane")["cursor"]
    t = launcher.transcripts[LANE_SID]
    t.add("user", "And the tests?")
    t.add("tool_call", "pytest")
    t.add("assistant", "Tests pass")
    t.add("thinking", "secret thoughts")
    t.add("assistant", "Pushed")
    answer = reading.read_output(launcher.get, "Lane", cursor)
    assert answer["text"] == "Tests pass\n\nPushed"
    assert answer["truncated"] is False and answer["cursor"] == f"v1.{t.log_id}.{t.size}"
    again = reading.read_output(launcher.get, "Lane", answer["cursor"])
    assert again["text"] == "" and again["message"] == "Nothing new since the last read."


def test_a_replaced_history_answers_reset(launcher):
    cursor = reading.read_output(launcher.get, "Lane")["cursor"]
    fresh = Transcript(log_id="log0000000000002")
    fresh.add("assistant", "A new conversation")
    launcher.transcripts[LANE_SID] = fresh
    answer = reading.read_output(launcher.get, "Lane", cursor)
    assert answer["reset"] is True and answer["text"] == "A new conversation"
    assert answer["cursor"].startswith("v1.log0000000000002.")


def test_a_cursor_past_the_end_answers_reset(launcher):
    t = launcher.transcripts[LANE_SID]
    answer = reading.read_output(launcher.get, "Lane", f"v1.{t.log_id}.{t.size + 999}")
    assert answer["reset"] is True and answer["text"] == "Done building"


def test_text_over_the_cap_is_truncated_and_the_cursor_resumes(launcher):
    t = launcher.transcripts[LANE_SID]
    cursor = f"v1.{t.log_id}.{t.size}"
    t.add("assistant", "a" * 3000)
    second = t.add("assistant", "b" * 3000)
    first = reading.read_output(launcher.get, "Lane", cursor)
    assert first["text"] == "a" * 3000 and first["truncated"] is True
    assert first["cursor"] == f"v1.{t.log_id}.{second}"
    rest = reading.read_output(launcher.get, "Lane", first["cursor"])
    assert rest["text"] == "b" * 3000 and rest["truncated"] is False


def test_one_reply_over_the_cap_is_cut(launcher):
    launcher.transcripts[LANE_SID].add("assistant", "x" * 9000)
    answer = reading.read_output(launcher.get, "Lane")
    assert len(answer["text"]) == reading.TEXT_CAP and answer["truncated"] is True


def test_a_bad_cursor_is_refused(launcher):
    with pytest.raises(VoiceToolError, match="cursor"):
        reading.read_output(launcher.get, "Lane", "not-a-cursor")


def test_an_ended_session(launcher):
    session = reading.find(launcher.get, "Lane")
    launcher.sessions = []
    with pytest.raises(VoiceToolError) as raised:
        reading._newest(launcher.get, session)
    assert str(raised.value) == SESSION_ENDED


def test_an_unreadable_history_falls_back_to_the_exchange(launcher):
    launcher.unreadable[LANE_SID] = "unsupported_agent"
    launcher.exchanges[LANE_SID] = {"available": True, "source": "launcher",
                                    "assistant": {"text": "From the screen", "timestamp": None}}
    answer = reading.read_output(launcher.get, "Lane")
    assert answer["text"] == "From the screen" and answer["incomplete"] is True
    assert answer["message"] == reading.INCOMPLETE and answer["cursor"] is None


def _mixed(launcher):
    """A transcript with every kind of entry the history must sort out."""
    t = launcher.transcripts[LANE_SID] = Transcript()
    t.add("user", "Build it")
    t.add("thinking", "hmm")
    t.add("tool_call", "Bash ls")
    t.add("tool_result", "a.py")
    t.add("assistant", "Built")
    t.add("system", "<task-notification>", label="task-notification")
    t.add("user", "chief-inbox: pending", auto="doorbell")
    t.add("assistant", "sub-agent note", sidechain=True)
    t.add("user", "sub-agent prompt", sidechain=True)
    t.add("assistant", "Read the inbox")
    return t


def test_history_gives_both_sides_in_order_without_tools(launcher):
    t = _mixed(launcher)
    answer = reading.read_output(launcher.get, "Lane", history=20)
    assert answer["messages"] == [
        {"from": "owner", "text": "Build it", "time": None},
        {"from": "session", "text": "Built", "time": None},
        {"from": "automatic", "origin": "doorbell", "text": "chief-inbox: pending", "time": None},
        {"from": "session", "text": "Read the inbox", "time": None},
    ]
    assert answer["older"] is None and answer["truncated"] is False
    assert answer["cursor"] == f"v1.{t.log_id}.{t.size}"


def test_without_history_the_answer_and_its_read_are_unchanged(launcher):
    t = _mixed(launcher)
    answer = reading.read_output(launcher.get, "Lane")
    assert answer == {"session": LANE_SID[:8], "name": "Lane", "text": "Read the inbox", "truncated": False,
                      "times": [None], "cursor": f"v1.{t.log_id}.{t.size}"}
    assert launcher.calls[-1][1] == {"limit": 10}


def test_older_messages_are_paged_to_the_start(launcher):
    _mixed(launcher)
    first = reading.read_output(launcher.get, "Lane", history=3)
    assert [m["text"] for m in first["messages"]] == ["Built", "chief-inbox: pending", "Read the inbox"]
    rest = reading.read_output(launcher.get, "Lane", before=first["older"])
    assert [m["text"] for m in rest["messages"]] == ["Build it"]
    assert rest["older"] is None and rest["cursor"] is None


def test_history_stays_under_the_text_cap_and_resumes(launcher):
    t = launcher.transcripts[LANE_SID] = Transcript()
    for letter in "abc":
        t.add("assistant", letter * 1800)
    t.add("user", "d" * 9000)
    seen, before = [], None
    while True:
        answer = reading.read_output(launcher.get, "Lane", history=50, before=before)
        assert sum(len(m["text"]) for m in answer["messages"]) <= reading.TEXT_CAP
        seen = [m["text"][0] for m in answer["messages"]] + seen
        before = answer["older"]
        if before is None:
            break
    assert seen == ["a", "b", "c", "d"]


def test_history_follows_a_page_the_route_cut_short(launcher):
    t = _mixed(launcher)

    def short(path, params=None):
        body = launcher.get(path, params)
        if path.endswith("/transcript"):
            end = int((params or {}).get("before", t.size))
            one = [e for e in t.entries if e["offset"] < end][-1]
            body.update(entries=[dict(one)], next_cursor=one["offset"] or None)
        return body

    answer = reading.read_output(short, "Lane", history=2)
    assert [m["text"] for m in answer["messages"]] == ["chief-inbox: pending", "Read the inbox"]
    assert answer["older"] is not None


def test_history_of_a_replaced_transcript_answers_reset(launcher):
    older = reading.read_output(launcher.get, "Lane", history=1)["older"]
    fresh = launcher.transcripts[LANE_SID] = Transcript(log_id="log0000000000002")
    fresh.add("assistant", "A new conversation")
    answer = reading.read_output(launcher.get, "Lane", before=older)
    assert answer["reset"] is True and [m["text"] for m in answer["messages"]] == ["A new conversation"]


def test_history_refuses_a_cursor_too(launcher):
    cursor = reading.read_output(launcher.get, "Lane")["cursor"]
    with pytest.raises(VoiceToolError, match="not both"):
        reading.read_output(launcher.get, "Lane", cursor, history=5)
    with pytest.raises(VoiceToolError, match="cursor"):
        reading.read_output(launcher.get, "Lane", before=cursor)


def test_history_of_an_unreadable_session_says_so(launcher):
    launcher.unreadable[LANE_SID] = "unsupported_agent"
    launcher.exchanges[LANE_SID] = {"available": True, "assistant": {"text": "From the screen"}}
    answer = reading.read_output(launcher.get, "Lane", history=5)
    assert answer["text"] == "From the screen" and answer["incomplete"] is True
    assert "Earlier messages cannot be read" in answer["message"]


NOW = datetime(2026, 12, 24, 12, 0, tzinfo=timezone.utc).timestamp()


def _ago(minutes: float) -> str:
    return datetime.fromtimestamp(NOW - minutes * 60, tz=timezone.utc).isoformat().replace("+00:00", "Z")


def _at(stamp: str) -> float:
    return datetime.fromisoformat(stamp.replace("Z", "+00:00")).timestamp()


def _timed(launcher):
    """Two hours of a session: tool calls, a doorbell and a notification among
    what the owner and the session said."""
    t = launcher.transcripts[LANE_SID] = Transcript()
    t.add("user", "Old ask", timestamp=_ago(120))
    t.add("assistant", "Old answer", timestamp=_ago(119))
    t.add("user", "Recent ask", timestamp=_ago(30))
    t.add("tool_call", "Bash ls", timestamp=_ago(29))
    t.add("tool_result", "a.py", timestamp=_ago(29))
    t.add("system", "<task-notification>", label="task-notification", timestamp=_ago(20))
    t.add("user", "chief-inbox: pending", auto="doorbell", timestamp=_ago(10))
    t.add("assistant", "Recent answer", timestamp=_ago(5))
    return t


@pytest.mark.parametrize("since", ["1h", "last 60 minutes", "60m", _ago(60)])
def test_since_keeps_only_owner_and_session_messages_of_the_window(launcher, since):
    _timed(launcher)
    answer = reading.read_output(launcher.get, "Lane", since=since, now=NOW)
    assert [(m["from"], m["text"]) for m in answer["messages"]] == [("owner", "Recent ask"),
                                                                    ("session", "Recent answer")]
    assert [_at(m["time"]) for m in answer["messages"]] == [NOW - 1800, NOW - 300]
    assert _at(answer["since"]) == NOW - 3600 and _at(answer["now"]) == NOW
    assert answer["truncated"] is False and answer["older"] is None and "message" not in answer


def test_an_empty_window_says_so(launcher):
    _timed(launcher)
    answer = reading.read_output(launcher.get, "Lane", since="1m", now=NOW)
    assert answer["messages"] == [] and answer["older"] is None
    assert answer["message"] == "No messages since then."


def test_a_window_past_the_cap_says_so_and_before_keeps_the_window(launcher):
    t = launcher.transcripts[LANE_SID] = Transcript()
    t.add("assistant", "outside", timestamp=_ago(90))
    for index in range(5):
        t.add("assistant", str(index) * 4000, timestamp=_ago(50 - index))
    first = reading.read_output(launcher.get, "Lane", since="1h", now=NOW)
    assert first["truncated"] is True and "before" in first["message"]
    assert sum(len(m["text"]) for m in first["messages"]) <= reading.LONG_CAP
    # Later, and with no since: the cursor still carries the window's start.
    rest = reading.read_output(launcher.get, "Lane", before=first["older"], now=NOW + 7200)
    assert [m["text"][0] for m in rest["messages"] + first["messages"]] == list("01234")
    assert rest["older"] is None and rest["since"] == first["since"]


def test_a_window_reports_messages_with_no_time(launcher):
    t = launcher.transcripts[LANE_SID] = Transcript()
    t.add("user", "when?")
    t.add("assistant", "now", timestamp=_ago(1))
    answer = reading.read_output(launcher.get, "Lane", since="1h", now=NOW)
    assert [m["text"] for m in answer["messages"]] == ["now"]
    assert "1 messages carry no time" in answer["message"]


def test_full_pages_every_message_with_long_ones_whole(launcher):
    t = _timed(launcher)
    t.add("assistant", "z" * 9000, timestamp=_ago(1))
    first = reading.read_output(launcher.get, "Lane", full=True, history=2, now=NOW)
    assert first["messages"][-1]["text"] == "z" * 9000 and "truncated" not in first["messages"][-1]
    assert first["truncated"] is True and "not the whole conversation" in first["message"]
    assert first["older"].startswith("f1.")
    assert all(m["time"] for m in first["messages"])
    everything = list(first["messages"])
    before = first["older"]
    while before:
        page = reading.read_output(launcher.get, "Lane", before=before, now=NOW)
        everything = page["messages"] + everything
        before = page["older"]
    assert [m["from"] for m in everything] == ["owner", "session", "owner", "automatic", "session", "session"]


@pytest.mark.parametrize("args, said", [
    ({"since": "yesterday-ish"}, "Say since"),
    ({"since": "1h", "full": True}, "not both"),
    ({"since": "1h", "cursor": "v1.a.1"}, "not both"),
    ({"full": True, "cursor": "v1.a.1"}, "not both"),
    ({"before": "w1.log.5"}, "cursor"),
])
def test_bad_window_and_full_arguments_are_refused(launcher, args, said):
    with pytest.raises(VoiceToolError, match=said):
        reading.read_output(launcher.get, "Lane", **args)


def test_text_answers_carry_each_reply_time(launcher):
    t = _timed(launcher)
    cursor = f"v1.{t.log_id}.0"
    answer = reading.read_output(launcher.get, "Lane", cursor)
    assert [_at(stamp) for stamp in answer["times"]] == [NOW - 119 * 60, NOW - 300]
    newest = reading.read_output(launcher.get, "Lane")
    assert [_at(stamp) for stamp in newest["times"]] == [NOW - 300]


class _Clock:
    """A fake clock that a fake sleep moves forward."""

    def __init__(self) -> None:
        self.now = 0.0
        self.sleeps = []

    def __call__(self) -> float:
        return self.now


def _wait(launcher, *, on_tick=None, timeout_s=10, caller_gone=None):
    clock = _Clock()

    async def sleep(seconds):
        clock.sleeps.append(seconds)
        clock.now += seconds
        if on_tick:
            on_tick(len(clock.sleeps))

    async def gone():
        return bool(caller_gone and caller_gone(len(clock.sleeps)))

    async def main():
        return await reading.wait_for_reply(
            launcher.get, "Lane", timeout_s, caller_gone=gone, sleep=sleep, clock=clock)

    return anyio.run(main), clock


def test_wait_returns_when_the_turn_ends(launcher):
    launcher.sessions[0]["board_status"] = "working"
    t = launcher.transcripts[LANE_SID]

    def tick(n):
        if n == 3:
            t.add("assistant", "All done")
            launcher.sessions[0]["board_status"] = "idle-finished"

    answer, clock = _wait(launcher, on_tick=tick)
    assert answer["text"] == "All done" and answer["timed_out"] is False
    assert clock.sleeps == [reading.POLL_S] * 3


def test_wait_times_out_with_what_is_new(launcher):
    launcher.sessions[0]["board_status"] = "working"
    t = launcher.transcripts[LANE_SID]

    def tick(n):
        if n == 2:
            t.add("assistant", "Still going")

    answer, clock = _wait(launcher, on_tick=tick, timeout_s=5)
    assert answer["timed_out"] is True and answer["text"] == "Still going"
    assert clock.now == 5


def test_wait_is_capped_at_the_settings_ceiling(launcher):
    launcher.sessions[0]["board_status"] = "working"
    answer, clock = _wait(launcher, timeout_s=600)
    assert answer["timed_out"] is True and clock.now == REPLY_TIMEOUT_MAX_S


def test_wait_without_a_timeout_uses_the_setting():
    assert reading.wait_seconds(None, 30) == 30
    assert reading.wait_seconds("soon", 30) == 30
    assert reading.wait_seconds(20, 30) == 20


def test_wait_stops_polling_when_the_caller_goes(launcher):
    launcher.sessions[0]["board_status"] = "working"
    answer, clock = _wait(launcher, caller_gone=lambda n: n >= 2)
    assert answer["timed_out"] is False and "went away" in answer["message"]
    polls = len([p for p in launcher.paths if p == "/api/claude-code/sessions"])
    assert len(clock.sleeps) == 2
    assert polls <= 5


def test_wait_ends_on_a_session_that_ends(launcher):
    launcher.sessions[0]["board_status"] = "working"

    def tick(n):
        if n == 1:
            launcher.sessions.clear()

    with pytest.raises(VoiceToolError):
        _wait(launcher, on_tick=tick)


def test_wait_returns_within_a_second_of_a_real_turn_end(launcher):
    """With the real clock and sleep: the answer lands within one poll."""
    launcher.sessions[0]["board_status"] = "working"
    t = launcher.transcripts[LANE_SID]
    ended_at = []

    async def main():
        async def finish():
            await anyio.sleep(0.3)
            t.add("assistant", "Finished")
            launcher.sessions[0]["board_status"] = "idle-finished"
            ended_at.append(time.monotonic())

        async with anyio.create_task_group() as tg:
            tg.start_soon(finish)
            answer = await reading.wait_for_reply(launcher.get, "Lane", 10)
        return answer, time.monotonic()

    answer, returned_at = anyio.run(main)
    assert answer["text"] == "Finished"
    assert returned_at - ended_at[0] <= 1.0 + 0.5


def test_wait_is_cancelled_with_its_caller(launcher):
    launcher.sessions[0]["board_status"] = "working"

    async def main():
        with anyio.move_on_after(0.2):
            await reading.wait_for_reply(launcher.get, "Lane", 10)
        polls = len(launcher.paths)
        await anyio.sleep(1.5)
        return polls, len(launcher.paths)

    before, after = anyio.run(main)
    assert before == after


# ------------------------------------------------- live steps (show_steps)


def _working():
    return {"working": True, "since": "2026-01-01T00:00:00Z", "actions": 1, "last": "Thinking"}


def _call(t, label, name="Bash", verb="ran"):
    """One quick tool call: written and finished between two polls."""
    t.add("tool_call", "", name=name, label=label, summary="cmd", action={"verb": verb}, result="ok")


def _steps_wait(launcher, *, timeout_s, steps, on_tick, on_step=None, resume=None, clock=None, pacing=Pacing()):
    clock = clock or _Clock()

    async def sleep(seconds):
        clock.sleeps.append(seconds)
        clock.now += seconds
        on_tick(len(clock.sleeps))

    async def main():
        return await reading.wait_for_reply(launcher.get, "Lane", timeout_s, steps=steps, on_step=on_step,
                                            sleep=sleep, clock=clock, resume=resume, pacing=pacing)

    return anyio.run(main)


def _busy_turn(launcher, calls_per_tick, *, finish_at=None):
    """A working session making several quick calls between every two polls."""
    launcher.sessions[0]["board_status"] = "working"
    t = launcher.transcripts[LANE_SID]
    t.activity = _working()
    made = []

    def tick(n):
        if finish_at is not None and n >= finish_at:
            t.add("assistant", "All done")
            t.activity = None
            launcher.sessions[0]["board_status"] = "idle-finished"
            return
        for i in range(calls_per_tick):
            label = f"Step {len(made) + 1}"
            _call(t, label)
            made.append(label)

    return tick, made


@pytest.mark.parametrize("steps", [True, False])
def test_every_quick_call_is_a_step_and_none_is_dropped_between_polls(launcher, steps):
    tick, made = _busy_turn(launcher, 5, finish_at=4)
    answer = _steps_wait(launcher, timeout_s=30, steps=steps, on_tick=tick, pacing=Pacing(hold_s=15))
    assert answer["text"] == "All done" and answer["timed_out"] is False
    if steps:
        assert len(made) == 15 and answer["steps"] == ["3 earlier steps"] + made[3:]
    else:
        assert "steps" not in answer and "progress" not in answer


def test_new_steps_are_reported_after_the_hold(launcher):
    tick, made = _busy_turn(launcher, 2)
    clock = _Clock()
    answer = _steps_wait(launcher, timeout_s=REPLY_TIMEOUT_MAX_S, steps=True, on_tick=tick, clock=clock)
    assert answer["timed_out"] is True and clock.now == Pacing().hold_s == 3
    assert len(made) == 2 * 3 and answer["steps"][-1] == made[-1]
    assert answer["progress"].startswith("Still working, ") and "Steps since the last update: " in answer["progress"]
    assert answer["message"] == answer["progress"] + " Say this, then call wait_for_reply again for the next update."


def test_the_next_wait_picks_up_every_step_made_between_the_two_calls(launcher):
    """Three slices of a busy turn, with calls made while no wait runs: every
    call is heard exactly once across the answers."""
    tick, made = _busy_turn(launcher, 1)
    resume = reading.ResumePoints()
    clock = _Clock()
    heard = []
    for _ in range(3):
        answer = _steps_wait(launcher, timeout_s=6, steps=True, on_tick=tick, resume=resume, clock=clock)
        assert answer["timed_out"] is True and "earlier step" not in " ".join(answer["steps"])
        heard += answer["steps"]
        _call(launcher.transcripts[LANE_SID], f"Between {len(heard)}")
        made.append(f"Between {len(heard)}")
    assert heard == made[:-1]


def test_an_unchanged_still_working_is_not_said_again_inside_the_gap(launcher):
    launcher.sessions[0]["board_status"] = "working"
    launcher.transcripts[LANE_SID].activity = _working()
    resume, clock, pace = reading.ResumePoints(), _Clock(), Pacing(hold_s=3, gap_s=20)

    def wait(timeout_s):
        return _steps_wait(launcher, timeout_s=timeout_s, steps=True, on_tick=lambda n: None,
                           resume=resume, clock=clock, pacing=pace)

    quiet = wait(8)
    assert clock.now == 8 and quiet["message"] == reading.NOTHING_NEW and "progress" not in quiet
    spoken = wait(30)
    assert clock.now == 20 and spoken["progress"].endswith("No new steps since the last update.")
    again = wait(30)
    assert clock.now == 40 and again["progress"]


def test_a_turn_that_ends_between_two_waits_answers_at_once(launcher):
    tick, _made = _busy_turn(launcher, 1)
    resume, clock = reading.ResumePoints(), _Clock()
    _steps_wait(launcher, timeout_s=30, steps=True, on_tick=tick, resume=resume, clock=clock)
    launcher.sessions[0]["board_status"] = "idle-finished"
    before = clock.now
    answer = _steps_wait(launcher, timeout_s=30, steps=True, on_tick=tick, resume=resume, clock=clock)
    assert answer["timed_out"] is False and clock.now == before


def test_pacing_is_bounded_and_read_from_the_block():
    assert pacing.parse({}) == Pacing(3, 20) and pacing.parse(None) == Pacing(3, 20)
    assert pacing.parse({"reply_hold_s": 99, "update_gap_s": 1}) == Pacing(15, 5)


def test_a_saved_pacing_is_read_by_the_next_wait_without_a_restart():
    """The tray restarts the connector when its parsed config changes, so the
    pacing stays outside it and is read from the block each time."""
    block = {}
    cfg = WebappConfig(voice_connector=block)
    assert pacing.live(lambda: cfg) == Pacing()
    block.update({"reply_hold_s": 5, "update_gap_s": 60})
    assert pacing.live(lambda: cfg) == Pacing(5, 60)
    assert vc_config.parse(block) == vc_config.parse({})


def test_a_stale_resume_point_is_not_replayed():
    points = reading.ResumePoints()
    points.keep(LANE_SID, "v1.log.10", now=0)
    assert points.take(LANE_SID, now=reading.RESUME_TTL_S + 1) is None
    points.keep(LANE_SID, "v1.log.10", now=0)
    points.keep(LANE_SID, "v1.log.5", now=1, if_none=True)
    assert points.take(LANE_SID, now=2) == "v1.log.10" and points.take(LANE_SID, now=2) is None


def test_each_new_step_is_pushed_once_as_it_is_seen(launcher):
    tick, made = _busy_turn(launcher, 2, finish_at=3)
    pushed = []

    async def sink(step, number):
        pushed.append((step, number))

    answer = _steps_wait(launcher, timeout_s=30, steps=True, on_tick=tick, on_step=sink)
    assert pushed == [(step, n) for n, step in enumerate(made, start=1)] and answer["steps"] == made


def test_a_sink_that_fails_never_stops_the_wait(launcher):
    tick, made = _busy_turn(launcher, 1)

    async def broken(step, number):
        raise RuntimeError("stream closed")

    answer = _steps_wait(launcher, timeout_s=3, steps=True, on_tick=tick, on_step=broken)
    assert answer["timed_out"] is True and answer["steps"] == made


def test_steps_are_named_by_description_or_verb_and_runs_are_folded():
    log = StepLog(LANE_SID)
    log.take([
        {"kind": "tool_call", "offset": 1, "label": "Locate the route", "summary": "rg x"},
        {"kind": "tool_call", "offset": 2, "label": "a.py", "summary": "a.py", "action": {"verb": "read"}},
        {"kind": "tool_call", "offset": 2, "label": "b.py", "summary": "b.py", "action": {"verb": "read"}},
        {"kind": "tool_call", "offset": 3, "label": "ls", "summary": "ls", "name": "Bash", "action": {"verb": "ran"}},
        {"kind": "tool_call", "offset": 4, "label": "x", "summary": "x", "sidechain": True},
        {"kind": "assistant", "offset": 5, "text": "hi"},
    ])
    log.take([{"kind": "tool_call", "offset": 3, "label": "ls", "summary": "ls", "name": "Bash"}])
    assert log.recent() == ["Locate the route", "Read a file (2 times)", "Ran Bash"]


def test_progress_counts_from_the_turn_start():
    log = StepLog(LANE_SID)
    log.note(_working())
    log.steps.append("Run the unit suite")
    assert log.progress(7, now=lambda: datetime(2026, 1, 1, 0, 1, 30, tzinfo=timezone.utc)) == (
        "Still working, 90 s in. Steps since the last update: Run the unit suite.")
    assert StepLog(LANE_SID).progress(7) == "Still working, 7 s in. No new steps since the last update."

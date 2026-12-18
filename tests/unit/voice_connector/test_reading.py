"""``read_output`` and ``wait_for_reply`` against a fake launcher: the cursor
returns only newer assistant text, a replaced history answers ``reset``, long
text is cut with ``truncated``, and the wait ends on the turn, the timeout or
the caller going away."""

from __future__ import annotations

import time
from datetime import datetime, timezone

import anyio
import pytest

from src.voice_connector import reading, steering
from src.voice_connector.answers import SESSION_ENDED, VoiceToolError
from src.voice_connector.config import REPLY_TIMEOUT_MAX_S
from src.voice_connector.steps import StepLog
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
                      "cursor": f"v1.{t.log_id}.{t.size}"}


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
    assert reading.wait_seconds(None, 90) == 90
    assert reading.wait_seconds("soon", 90) == 90
    assert reading.wait_seconds(20, 90) == 20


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


def _steps_wait(launcher, *, timeout_s, steps, on_tick):
    clock = _Clock()

    async def sleep(seconds):
        clock.sleeps.append(seconds)
        clock.now += seconds
        on_tick(len(clock.sleeps))

    async def main():
        return await reading.wait_for_reply(launcher.get, "Lane", timeout_s, steps=steps, sleep=sleep, clock=clock)

    return anyio.run(main)


def _working(last):
    return {"working": True, "since": "2026-01-01T00:00:00Z", "actions": 1, "last": last}


@pytest.mark.parametrize("steps", [True, False])
def test_wait_reports_the_status_steps_only_when_switched_on(launcher, steps):
    launcher.sessions[0]["board_status"] = "working"
    t = launcher.transcripts[LANE_SID]
    seen = ["Locate the resume route", "Thinking", "Running Bash", "Locate the resume route", "Writing a reply"]
    t.activity = _working(seen[0])

    def tick(n):
        if n < len(seen):
            t.activity = _working(seen[n])
        else:
            t.add("assistant", "All done")
            t.activity = None
            launcher.sessions[0]["board_status"] = "idle-finished"

    answer = _steps_wait(launcher, timeout_s=30, steps=steps, on_tick=tick)
    assert answer["text"] == "All done" and answer["timed_out"] is False
    if steps:
        assert answer["steps"] == ["Locate the resume route", "Running Bash"]
    else:
        assert "steps" not in answer and "progress" not in answer


def test_a_timed_out_wait_says_it_is_still_working(launcher, monkeypatch):
    launcher.sessions[0]["board_status"] = "working"
    t = launcher.transcripts[LANE_SID]
    t.activity = _working("Run the unit suite")
    answer = _steps_wait(launcher, timeout_s=3, steps=True, on_tick=lambda n: None)
    assert answer["timed_out"] is True and answer["text"] == "" and answer["steps"] == ["Run the unit suite"]
    assert answer["progress"].startswith("Still working, ") and answer["progress"].endswith(
        " s in. Latest steps: Run the unit suite.")
    assert answer["message"] == answer["progress"] + " Say this, then call wait_for_reply again to hear the next steps."


def test_each_new_step_is_pushed_once_as_it_is_seen(launcher):
    launcher.sessions[0]["board_status"] = "working"
    t = launcher.transcripts[LANE_SID]
    seen = ["Locate the resume route", "Thinking", "Running Bash", "Running Bash", "Edit the route"]
    t.activity = _working(seen[0])
    pushed = []

    async def sink(step, number):
        pushed.append((step, number))

    def tick(n):
        if n < len(seen):
            t.activity = _working(seen[n])
        else:
            t.add("assistant", "All done")
            t.activity = None
            launcher.sessions[0]["board_status"] = "idle-finished"

    clock = _Clock()

    async def sleep(seconds):
        clock.sleeps.append(seconds)
        clock.now += seconds
        tick(len(clock.sleeps))

    async def main():
        return await reading.wait_for_reply(launcher.get, "Lane", 30, steps=True, on_step=sink,
                                            sleep=sleep, clock=clock)

    answer = anyio.run(main)
    assert pushed == [("Locate the resume route", 1), ("Running Bash", 2), ("Edit the route", 3)]
    assert answer["steps"] == [step for step, _ in pushed]


def test_a_sink_that_fails_never_stops_the_wait(launcher):
    launcher.sessions[0]["board_status"] = "working"
    launcher.transcripts[LANE_SID].activity = _working("Run the unit suite")

    async def broken(step, number):
        raise RuntimeError("stream closed")

    clock = _Clock()

    async def sleep(seconds):
        clock.now += seconds

    async def main():
        return await reading.wait_for_reply(launcher.get, "Lane", 3, steps=True, on_step=broken,
                                            sleep=sleep, clock=clock)

    answer = anyio.run(main)
    assert answer["timed_out"] is True and answer["steps"] == ["Run the unit suite"]



def test_progress_counts_from_the_turn_start_and_a_send_speaks_it():
    log = StepLog(LANE_SID)
    log.note(_working("Run the unit suite"))
    assert log.progress(7, now=lambda: datetime(2026, 1, 1, 0, 1, 30, tzinfo=timezone.utc)) == (
        "Still working, 90 s in. Latest steps: Run the unit suite.")
    assert StepLog(LANE_SID).progress(7) == "Still working, 7 s in. No steps reported yet."
    part = steering.reply_part({"text": "", "timed_out": True, "steps": ["a"], "progress": "Still working, 9 s in."}, 50)
    assert part["steps"] == ["a"] and part["message"] == "Still working, 9 s in. Call wait_for_reply again to hear the rest."

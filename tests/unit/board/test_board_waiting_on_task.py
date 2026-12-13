"""A session waiting on its own background task is not waiting on a human.

Claude fixtures are the transcript tail a Claude lane leaves when its turn ends with a
backgrounded Bash plus a ``Monitor`` armed on it, in Claude Code's real line
shapes: a ``Monitor`` ack carries ``toolUseResult.taskId``, a monitor event is
a ``<task-notification>`` with no ``<status>``, and a monitor's end carries one. Antigravity fixtures are its conversation-log
steps: the launch step names the task id, the task reports back through a
``SYSTEM_MESSAGE`` from ``sender=<id>``, and ``manage_task`` answers a status
or kill call in a plain tool-result step.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from pathlib import Path

from src import board
from tests.unit.board._support import (
    NOW,
    _bash_tool_use_line,
    _iso,
    _live,
    _msg_line,
    _state_row,
    _tool_use_notification_line,
    _transcript_file,
)

STAMP = NOW - timedelta(minutes=10)
AGY_TASK = "conv-1/task-8"
FILLER = (json.dumps({"type": "system", "content": "x" * 400}) + "\n") * 700  # past the tail window


def _line(kind: str, ts: datetime, content: list, **extra) -> str:
    return json.dumps({
        "type": kind, "timestamp": _iso(ts), "message": {"role": kind, "content": content}, **extra,
    }) + "\n"


def _bash_launch(ts: datetime) -> str:
    """A backgrounded Bash and its synchronous "running" ack."""
    ack = [{"type": "tool_result", "tool_use_id": "toolu_gate", "content": "running in background"}]
    return _bash_tool_use_line(ts, "toolu_gate") + "\n" + _line("user", ts, ack)


def _monitor_launch(ts: datetime, task_id: str = "bmon1") -> str:
    """The assistant ``Monitor`` call and its launch ack."""
    call = [{"type": "tool_use", "id": "toolu_mon", "name": "Monitor", "input": {"command": "tail -f gate.log"}}]
    ack = [{"type": "tool_result", "tool_use_id": "toolu_mon", "content": "Monitor started"}]
    return _line("assistant", ts, call) + _line("user", ts, ack, toolUseResult={"taskId": task_id})


def _monitor_notification(ts: datetime, *, ended: bool, task_id: str = "bmon1") -> str:
    """A delivered (enqueue + dequeue) monitor event, or its terminal notice."""
    body = (
        f'<task-id>{task_id}</task-id>\n<status>completed</status>\n<summary>Monitor "gate" stream ended</summary>'
        if ended else
        f'<task-id>{task_id}</task-id>\n<summary>Monitor event: "gate"</summary>\n<event>[hb]</event>'
    )
    enqueue = {"type": "queue-operation", "operation": "enqueue", "timestamp": _iso(ts),
               "content": f"<task-notification>\n{body}\n</task-notification>"}
    dequeue = {"type": "queue-operation", "operation": "dequeue", "timestamp": _iso(ts)}
    return json.dumps(enqueue) + "\n" + json.dumps(dequeue) + "\n"


def _status(tmp_path: Path, content: str, *, hook: str = "needs-you", minutes: int = 10) -> str:
    row = _state_row("E:/x/y", status=hook, updated_min_ago=minutes)
    row["transcript_path"] = _transcript_file(tmp_path, NOW - timedelta(minutes=minutes), content)
    return board.merge_sessions([_live("aaa", "E:/x/y", 90)], {"t": row}, now=NOW)[0]["status"]


def test_background_bash_plus_monitor_is_waiting_on_task_and_events_do_not_end_it(tmp_path: Path):
    launched = _bash_launch(STAMP) + _monitor_launch(STAMP)
    assert _status(tmp_path, launched) == "waiting-on-task"
    assert _status(tmp_path, launched + _monitor_notification(STAMP, ended=False)) == "waiting-on-task"


def test_ended_monitor_and_notified_bash_return_to_the_normal_status(tmp_path: Path):
    content = (
        _bash_launch(STAMP) + _tool_use_notification_line(STAMP, "bgate", "toolu_gate") + "\n"
        + _monitor_launch(STAMP) + _monitor_notification(STAMP, ended=True)
        + _msg_line("assistant", STAMP) + "\n"
    )
    assert _status(tmp_path, content) == "idle-finished"


def test_monitor_whose_launch_scrolled_out_of_the_window_is_still_pending(tmp_path: Path):
    """Chatty events push the launch line past the tail window; the events
    themselves prove the monitor is alive until its end arrives."""
    events = _monitor_launch(STAMP) + FILLER + _monitor_notification(STAMP, ended=False)
    assert _status(tmp_path, events) == "waiting-on-task"
    ended = events + _monitor_notification(STAMP, ended=True) + _msg_line("assistant", STAMP) + "\n"
    assert _status(tmp_path, ended) == "idle-finished"


def test_monitor_pending_past_thirty_minutes_is_stalled(tmp_path: Path):
    assert _status(tmp_path, _monitor_launch(NOW - timedelta(minutes=35)), minutes=35) == "stalled"


def test_unreadable_tail_stays_awaiting_input(tmp_path: Path):
    assert _status(tmp_path, "not json at all\n") == "awaiting-input"


def test_waiting_on_task_is_claude_turn_and_not_counted_as_needs_you():
    card = {"session_id": "s1", "status": "waiting-on-task", "label": ""}
    columns = board.build_board([card], {}, [])
    assert columns["claude_turn"] == [card]
    assert columns["your_turn"] == []


# --------------------------------------------------- Antigravity tasks

def _agy_step(source: str, kind: str, status: str, ts: datetime, content: str) -> str:
    return json.dumps({
        "step_index": 0, "source": source, "type": kind, "status": status,
        "created_at": _iso(ts), "content": content,
    }) + "\n"


def _agy_launch(ts: datetime = STAMP, *, task: str = AGY_TASK, description: str = "pytest -q") -> str:
    return _agy_step("MODEL", "RUN_COMMAND", "RUNNING", ts, (
        "Created At: x\nTool is running as a background task with task id: "
        f"{task}\nTask Description: {description}"
    ))


def _agy_message(content: str, *, task: str = AGY_TASK) -> str:
    return _agy_step("SYSTEM", "SYSTEM_MESSAGE", "DONE", STAMP, (
        "The following is a <SYSTEM_MESSAGE> not actually sent by the user.\n\n<SYSTEM_MESSAGE>\n"
        f"[Message] timestamp=x sender={task} priority=MESSAGE_PRIORITY_HIGH content={content}\n"
        "</SYSTEM_MESSAGE>"
    ))


def _agy_tool_result(content: str) -> str:
    return _agy_step("MODEL", "GENERIC", "DONE", STAMP, f"Created At: x\nCompleted At: x\n{content}")


def _agy_reply(text: str) -> str:
    return json.dumps({
        "step_index": 0, "source": "MODEL", "type": "PLANNER_RESPONSE", "status": "DONE",
        "created_at": _iso(STAMP), "content": text,
    }) + "\n"


def _agy_status(tmp_path: Path, content: str, *, minutes: int = 10, active_repos=frozenset({"y"})) -> str:
    row = _state_row(
        "E:/x/y", status="needs-you", updated_min_ago=minutes,
        agent="antigravity", launcher_session_id="aaa",
    )
    row["transcript_path"] = _transcript_file(tmp_path, NOW - timedelta(minutes=minutes), content)
    live = _live("aaa", "E:/x/y", 90, agent="antigravity")
    return board.merge_sessions([live], {"t": row}, now=NOW, active_issue_repos=active_repos)[0]["status"]


def test_agy_turn_ended_on_a_running_task_is_waiting_on_task(tmp_path: Path):
    running = (
        _agy_launch() + _agy_message("Background command is still running after 300s: pytest -q")
        + _agy_tool_result(f"Task: {AGY_TASK}\nStatus: RUNNING\nLog: x") + _agy_reply("Still waiting for `task-8`.")
    )
    assert _agy_status(tmp_path, running) == "waiting-on-task"


def test_agy_finished_or_canceled_task_returns_to_the_normal_status(tmp_path: Path):
    for end in (
        _agy_message(f'Task id "{AGY_TASK}" finished with result:\nCommand exited with code 0.'),
        _agy_message(f'Task id "{AGY_TASK}" was canceled with result:\n'),
        _agy_tool_result(f'Task "{AGY_TASK}" cancelled.'),
        _agy_tool_result(f"Task: {AGY_TASK}\nStatus: DONE\nLog: x"),
    ):
        assert _agy_status(tmp_path, _agy_launch() + end + _agy_reply("Done.")) == "awaiting-input"


def test_agy_timer_ends_when_it_fires_or_is_cancelled(tmp_path: Path):
    timer = _agy_launch(description="Timer: 1h 15m, Prompt: Check the gate")
    assert _agy_status(tmp_path, timer + _agy_reply("Waiting.")) == "waiting-on-task"
    for end in ("Check the gate", "Your scheduled timer was cancelled because you received another message."):
        assert _agy_status(tmp_path, timer + _agy_message(end) + _agy_reply("Done.")) == "awaiting-input"


def test_agy_running_proof_counts_when_the_launch_left_the_window(tmp_path: Path):
    assert _agy_status(tmp_path, _agy_tool_result(f"Task: {AGY_TASK}\nStatus: RUNNING\nLog: x")) == "waiting-on-task"


def test_agy_task_outstanding_past_thirty_minutes_is_stalled(tmp_path: Path):
    assert _agy_status(tmp_path, _agy_launch(NOW - timedelta(minutes=35)), minutes=35) == "stalled"


def test_agy_unreadable_tail_or_a_sub_agent_message_keeps_today_status(tmp_path: Path):
    assert _agy_status(tmp_path, "not json at all\n") == "awaiting-input"
    from_parent = _agy_message("Audit these files", task="conv-parent") + _agy_reply("Done.")
    assert _agy_status(tmp_path, from_parent) == "awaiting-input"


def test_agy_timer_past_its_own_length_is_over_even_with_no_fire_message(tmp_path: Path):
    # A timer that never logged firing (its wake was overtaken) cannot still be
    # running hours past its length: the finished turn reads finished, not stalled.
    timer = _agy_launch(NOW - timedelta(hours=6), description="Timer: 20m, Prompt: Check the run")
    finished = timer + _agy_reply("All done.")
    assert _agy_status(tmp_path, finished, minutes=300, active_repos=frozenset()) == "idle-finished"
    # A log ending on a tool step is no proof of a clean stop.
    unproven = timer + _agy_tool_result("Command exited with code 0.")
    assert _agy_status(tmp_path, unproven, minutes=300, active_repos=frozenset()) == "awaiting-input"


def test_agy_timer_within_its_length_or_of_unreadable_length_is_still_waiting(tmp_path: Path):
    within = _agy_launch(NOW - timedelta(minutes=50), description="Timer: 1h 15m, Prompt: Check the run")
    assert _agy_status(tmp_path, within + _agy_reply("Waiting."), minutes=50) == "stalled"
    unreadable = _agy_launch(NOW - timedelta(hours=6), description="Timer: soon, Prompt: Check the run")
    assert _agy_status(tmp_path, unreadable + _agy_reply("Waiting."), minutes=300) == "waiting-on-task"

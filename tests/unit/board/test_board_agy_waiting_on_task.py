"""An Antigravity lane whose turn ended on its own background task is waiting
on that task, not on a human.

Fixtures are Antigravity's conversation-log steps in their real shapes: the
launch step names the task id, the task reports back through a
``SYSTEM_MESSAGE`` from ``sender=<id>``, and ``manage_task`` answers a status
or kill call in a plain tool-result step.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from pathlib import Path

from src import board
from tests.unit.board._support import NOW, _iso, _live, _state_row, _transcript_file

STAMP = NOW - timedelta(minutes=10)
TASK = "conv-1/task-8"


def _step(source: str, kind: str, status: str, ts: datetime, content: str) -> str:
    return json.dumps({
        "step_index": 0, "source": source, "type": kind, "status": status,
        "created_at": _iso(ts), "content": content,
    }) + "\n"


def _launch(ts: datetime = STAMP, *, task: str = TASK, description: str = "pytest -q") -> str:
    return _step("MODEL", "RUN_COMMAND", "RUNNING", ts, (
        "Created At: x\nTool is running as a background task with task id: "
        f"{task}\nTask Description: {description}"
    ))


def _message(content: str, *, task: str = TASK) -> str:
    return _step("SYSTEM", "SYSTEM_MESSAGE", "DONE", STAMP, (
        "The following is a <SYSTEM_MESSAGE> not actually sent by the user.\n\n<SYSTEM_MESSAGE>\n"
        f"[Message] timestamp=x sender={task} priority=MESSAGE_PRIORITY_HIGH content={content}\n"
        "</SYSTEM_MESSAGE>"
    ))


def _tool_result(content: str) -> str:
    return _step("MODEL", "GENERIC", "DONE", STAMP, f"Created At: x\nCompleted At: x\n{content}")


def _reply(text: str) -> str:
    return json.dumps({
        "step_index": 0, "source": "MODEL", "type": "PLANNER_RESPONSE", "status": "DONE",
        "created_at": _iso(STAMP), "content": text,
    }) + "\n"


def _status(tmp_path: Path, content: str, *, minutes: int = 10) -> str:
    row = _state_row(
        "E:/x/y", status="needs-you", updated_min_ago=minutes,
        agent="antigravity", launcher_session_id="aaa",
    )
    row["transcript_path"] = _transcript_file(tmp_path, NOW - timedelta(minutes=minutes), content)
    live = _live("aaa", "E:/x/y", 90, agent="antigravity")
    return board.merge_sessions([live], {"t": row}, now=NOW, active_issue_repos={"y"})[0]["status"]


def test_turn_ended_on_a_running_task_is_waiting_on_task(tmp_path: Path):
    running = (
        _launch() + _message("Background command is still running after 300s: pytest -q")
        + _tool_result(f"Task: {TASK}\nStatus: RUNNING\nLog: x") + _reply("Still waiting for `task-8`.")
    )
    assert _status(tmp_path, running) == "waiting-on-task"


def test_finished_or_canceled_task_returns_to_the_normal_status(tmp_path: Path):
    for end in (
        _message(f'Task id "{TASK}" finished with result:\nCommand exited with code 0.'),
        _message(f'Task id "{TASK}" was canceled with result:\n'),
        _tool_result(f'Task "{TASK}" cancelled.'),
        _tool_result(f"Task: {TASK}\nStatus: DONE\nLog: x"),
    ):
        assert _status(tmp_path, _launch() + end + _reply("Done.")) == "awaiting-input"


def test_timer_ends_when_it_fires_or_is_cancelled(tmp_path: Path):
    timer = _launch(description="Timer: 5s, Prompt: Check the gate")
    assert _status(tmp_path, timer + _reply("Waiting.")) == "waiting-on-task"
    for end in ("Check the gate", "Your scheduled timer was cancelled because you received another message."):
        assert _status(tmp_path, timer + _message(end) + _reply("Done.")) == "awaiting-input"


def test_running_proof_counts_when_the_launch_left_the_window(tmp_path: Path):
    assert _status(tmp_path, _tool_result(f"Task: {TASK}\nStatus: RUNNING\nLog: x")) == "waiting-on-task"


def test_task_outstanding_past_thirty_minutes_is_stalled(tmp_path: Path):
    assert _status(tmp_path, _launch(NOW - timedelta(minutes=35)), minutes=35) == "stalled"


def test_unreadable_tail_or_a_sub_agent_message_keeps_today_status(tmp_path: Path):
    assert _status(tmp_path, "not json at all\n") == "awaiting-input"
    from_parent = _message("Audit these files", task="conv-parent") + _reply("Done.")
    assert _status(tmp_path, from_parent) == "awaiting-input"

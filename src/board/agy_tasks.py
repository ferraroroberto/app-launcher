"""Background tasks an Antigravity lane started and has not yet seen end.

Antigravity ends its turn while its own background task (a long command, a
timer) runs, and its turn-end hook stamps ``needs-you`` like any clean stop.
Its conversation log names each task by id, so the Board can tell "waiting
on its own task" from "waiting for you" without matching prose:

* a step reading ``Tool is running as a background task with task id: <id>``
  opens a task; a ``Task Description: Timer:`` line marks it a timer;
* a ``SYSTEM_MESSAGE`` from ``sender=<id>`` reading ``Task id "<id>" finished``
  or ``was canceled``, or ``Your scheduled timer was cancelled``, closes it;
  for a timer, any message from its sender is the timer firing;
* a ``manage_task`` result ``Task "<id>" cancelled.`` (a kill) closes it, and
  a status result ``Task: <id>`` / ``Status: <S>`` closes it unless ``S`` is
  ``RUNNING``;
* a ``RUNNING`` status result or a "still running" message from the task
  proves it is alive when its launch step has left the tail window.
"""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any, Dict, List, Optional

from src.board.state import parse_iso

_LAUNCH_RE = re.compile(r"Tool is running as a background task with task id: (\S+)")
_TIMER_RE = re.compile(r"\nTask Description: Timer:")
_SENDER_RE = re.compile(r"\[Message\] timestamp=\S* sender=(\S+) priority=\S+ content=(.*)", re.S)
_KILLED_RE = re.compile(r'^Task "(\S+)" cancelled\.', re.M)
_STATUS_RE = re.compile(r"^Task: (\S+)\nStatus: ([A-Z_]+)", re.M)
_STILL_RUNNING = "Background command is still running"
_TIMER_CANCELLED = "Your scheduled timer was cancelled"


def _is_agy_step(obj: Dict[str, Any]) -> bool:
    return "step_index" in obj and isinstance(obj.get("content"), str)


def outstanding_agy_task_stamps(objects: List[Dict[str, Any]]) -> List[Optional[datetime]]:
    """Launch stamps of every Antigravity task in ``objects`` still running.

    ``objects`` is a transcript tail's parsed lines, oldest first; lines that
    are not Antigravity steps are ignored, so a Claude tail yields nothing. A
    task first seen through a proof of life carries that line's stamp, the
    latest it can have started.
    """
    open_tasks: Dict[str, Optional[datetime]] = {}
    timers: set = set()
    for obj in objects:
        if not _is_agy_step(obj):
            continue
        content: str = obj["content"]
        stamp = parse_iso(obj.get("created_at"))
        if obj.get("type") == "SYSTEM_MESSAGE":
            message = _SENDER_RE.search(content)
            if message is None:
                continue
            sender, body = message.group(1), message.group(2)
            ended = (
                body.startswith(f'Task id "{sender}" ')
                or body.startswith(_TIMER_CANCELLED)
                or sender in timers
            )
            if ended:
                open_tasks.pop(sender, None)
            elif body.startswith(_STILL_RUNNING):
                open_tasks.setdefault(sender, stamp)
            continue
        launch = _LAUNCH_RE.search(content)
        if launch is not None:
            open_tasks[launch.group(1)] = stamp
            if _TIMER_RE.search(content):
                timers.add(launch.group(1))
            continue
        for task in _KILLED_RE.findall(content):
            open_tasks.pop(task, None)
        for task, status in _STATUS_RE.findall(content):
            # state-literal-exempt: Antigravity's own manage_task word, read at the log boundary
            if status == "RUNNING":
                open_tasks.setdefault(task, stamp)
            else:
                open_tasks.pop(task, None)
    return list(open_tasks.values())

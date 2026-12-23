"""What the Board reads from an Antigravity log: its background tasks and its turn end.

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
  proves it is alive when its launch step has left the tail window;
* a timer whose own length (``Timer: 1h 15m``) has run out is over even when
  no fire message was logged: a wake overtaken by another one leaves none.
  A timer whose length cannot be read stays open with its age unknown.
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional

from src.board.live.state import parse_iso

_LAUNCH_RE = re.compile(r"Tool is running as a background task with task id: (\S+)")
_TIMER_RE = re.compile(r"\nTask Description: Timer: ([^,\n]*)")
_TIMER_PART_RE = re.compile(r"(\d+)([hms])")
_TIMER_UNITS = {"h": 3600, "m": 60, "s": 1}
_SENDER_RE = re.compile(r"\[Message\] timestamp=\S* sender=(\S+) priority=\S+ content=(.*)", re.S)
_KILLED_RE = re.compile(r'^Task "(\S+)" cancelled\.', re.M)
_STATUS_RE = re.compile(r"^Task: (\S+)\nStatus: ([A-Z_]+)", re.M)
_STILL_RUNNING = "Background command is still running"
_TIMER_CANCELLED = "Your scheduled timer was cancelled"
# A fired timer posts its message within seconds; the slack only absorbs a
# slow log write, so a timer past its length plus this is over.
_TIMER_FIRE_SLACK = timedelta(minutes=5)


def _is_agy_step(obj: Dict[str, Any]) -> bool:
    return "step_index" in obj and isinstance(obj.get("content"), str)


def agy_turn_ended_clean(objects: List[Dict[str, Any]]) -> Optional[bool]:
    """Whether an Antigravity log's last step is the model's finished reply.

    A turn that stopped cleanly ends on a ``PLANNER_RESPONSE`` step from the
    ``MODEL`` with status ``DONE``; any other last step (a tool step, an error,
    a cancelled reply) is not proof of a clean stop and reads ``False``.
    ``None`` when ``objects`` holds no Antigravity step at all.
    """
    steps = [obj for obj in objects if _is_agy_step(obj)]
    if not steps:
        return None
    last = steps[-1]
    return (
        last.get("source") == "MODEL"
        and last.get("type") == "PLANNER_RESPONSE"
        # state-literal-exempt: Antigravity's own step status, read at the log boundary
        and last.get("status") == "DONE"
    )


def _timer_length(text: str) -> Optional[timedelta]:
    """``1h 15m`` as a timedelta; ``None`` when any part of it is unreadable."""
    parts = text.split()
    if not parts or not all(_TIMER_PART_RE.fullmatch(part) for part in parts):
        return None
    return timedelta(seconds=sum(
        int(m.group(1)) * _TIMER_UNITS[m.group(2)]
        for m in (_TIMER_PART_RE.fullmatch(part) for part in parts)
    ))


def outstanding_agy_task_stamps(
    objects: List[Dict[str, Any]], now: Optional[datetime] = None,
) -> List[Optional[datetime]]:
    """Launch stamps of every Antigravity task in ``objects`` still running.

    ``objects`` is a transcript tail's parsed lines, oldest first; lines that
    are not Antigravity steps are ignored, so a Claude tail yields nothing. A
    task first seen through a proof of life carries that line's stamp, the
    latest it can have started. With ``now``, a timer past its own length is
    over, and one of unreadable length reports ``None`` (age unknown).
    """
    open_tasks: Dict[str, Optional[datetime]] = {}
    timers: Dict[str, Optional[timedelta]] = {}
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
            timer = _TIMER_RE.search(content)
            if timer is not None:
                timers[launch.group(1)] = _timer_length(timer.group(1))
            continue
        for task in _KILLED_RE.findall(content):
            open_tasks.pop(task, None)
        for task, status in _STATUS_RE.findall(content):
            # state-literal-exempt: Antigravity's own manage_task word, read at the log boundary
            if status == "RUNNING":
                open_tasks.setdefault(task, stamp)
            else:
                open_tasks.pop(task, None)
    if now is not None:
        for task, length in timers.items():
            if task not in open_tasks:
                continue
            started = open_tasks[task]
            if length is None:
                open_tasks[task] = None
            elif started is not None and now - started > length + _TIMER_FIRE_SLACK:
                del open_tasks[task]
    return list(open_tasks.values())

"""The last webapp wedges the tray had to force-restart, kept as a short list.

The tray writes a record when it force-restarts the webapp and settles its
outcome later; Settings > This PC > Diagnostics reads the list. The dated lines
in ``webapp/watchdog.log`` hold the full story. A record carries its likely cause
(:mod:`src.monitoring.failure_cause`) and the evidence behind it, which only the
saved log file shows.
"""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

from src import runtime_files
from src._json_io import atomic_write_json, read_text_held
from src.monitoring import webapp_stderr

STORE = Path(__file__).resolve().parents[2] / "webapp" / "self-heal-incidents.json"
# Few enough that the list fits one phone screenshot.
KEEP = 4

PENDING = "pending"
CAME_BACK = "came-back"
NOT_BACK = "not-back"
RESTART_FAILED = "restart-failed"

_STALL_LINE = re.compile(
    r"^(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d) \[ERROR\] (event loop blocked|no Python code ran) for "
)
_FRAME = re.compile(r'^\s+File "(.+)", line (\d+) in (.+)$')


@dataclass
class Incident:
    at: str                 # when the force-restart ran, local ISO time
    trigger: str            # why the ordinary self-heal was not enough
    health: str             # what the last probe saw (the manager's health words)
    failed_probes: int
    error: str = ""         # the failed restart's error class and message
    stall_frame: str = ""   # where the webapp was stuck, when a stall dump says
    pid_stopped: Optional[int] = None
    pid_started: Optional[int] = None
    outcome: str = PENDING
    settled_at: str = ""
    cause: str = ""         # the likely cause, one plain line
    still: str = ""         # what was failing after the forced restart did not help
    # One bundle of src/monitoring/failure_evidence.py per moment, oldest first.
    evidence: Dict[str, Dict[str, Any]] = field(default_factory=dict)

    @property
    def cause_text(self) -> str:
        return self.cause or "Cause unknown: not recorded"


class UnreadableStore(RuntimeError):
    """The incident file exists but does not hold a list of incidents."""


def load() -> List[Incident]:
    """The kept incidents, newest first; none is an empty list, unreadable raises."""
    if not STORE.exists():
        return []
    try:
        rows = json.loads(read_text_held(STORE))
        return [Incident(**row) for row in rows]
    except (OSError, ValueError, TypeError) as exc:
        raise UnreadableStore(f"{STORE.name}: {type(exc).__name__}") from exc


def save(incident: Incident) -> None:
    """Add ``incident``, or replace the one recorded at the same time."""
    try:
        kept = load()
    except UnreadableStore:
        kept = []  # a damaged list is replaced; the tray log still has the old incidents
    rows = [incident, *(row for row in kept if row.at != incident.at)][:KEEP]
    runtime_files.make_dirs(STORE.parent)
    atomic_write_json(runtime_files.checked(STORE), [asdict(row) for row in rows])


def page_row(incident: Incident) -> Dict[str, Any]:
    """One incident as Settings > Diagnostics shows it: the cause, never the evidence."""
    row = asdict(incident)
    del row["evidence"]
    return {**row, "cause": incident.cause_text}


def is_stack_line(line: str) -> bool:
    """Whether ``line`` is part of a thread stack dump (a traceback's lines are not)."""
    return "(most recent call first)" in line or bool(_FRAME.match(line))


def _frame_text(match: re.Match[str]) -> str:
    path = Path(match[1].replace("\\", "/"))
    return f"{'/'.join(path.parts[-2:])}:{match[2]} in {match[3]}"


def _top_frame(stack: List[str]) -> str:
    """The main thread's innermost frame: faulthandler prints that thread last."""
    frame = ""
    innermost = False
    for line in stack:
        if "(most recent call first)" in line:
            innermost = True
        elif innermost and (match := _FRAME.match(line)):
            frame, innermost = _frame_text(match), False
    return frame


def last_stall_frame(since: datetime) -> str:
    """Where the newest stall dump written after ``since`` was stuck, or ``""``.

    The previous run's file counts too: a restart that got as far as the spawn
    has already moved the wedged webapp's output there.
    """
    for path in (webapp_stderr.LOG_PATH, webapp_stderr.previous_path(webapp_stderr.LOG_PATH)):
        try:
            lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
        marks = [(i, m) for i, line in enumerate(lines) if (m := _STALL_LINE.match(line))]
        if not marks:
            continue
        index, mark = marks[-1]
        if datetime.fromisoformat(mark[1]) < since:
            continue
        if mark[2] == "event loop blocked":
            stack = lines[index + 1:]
        else:  # the C timer dumped before Python could date it
            stack = lines[marks[-2][0] + 1 if len(marks) > 1 else 0:index]
        if frame := _top_frame(stack):
            return frame
    return ""

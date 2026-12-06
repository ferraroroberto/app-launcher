"""The chief's queue triggers: events that may add a row to its plan queue.

Three triggers, each with its own switch and each off by default, because each
lets an event queue work nobody asked for: an issue carrying one configured
label, a default-branch workflow turning red, and a schedule entry falling due.
The launcher only stores them; fleet-config's drain reads them from
``GET /api/board/chief/settings`` and does the queueing, behind its own
auto-drain switch, worker cap and dispatch rails. A trigger never dispatches.

A schedule entry is one line, ``<every> <HH:MM> <repo>#<N> [brief path]``,
where ``every`` is ``daily`` or a weekday (``mon`` .. ``sun``). The line is
what Settings shows and what the config file stores; the settings payload
hands the drain each line parsed, so it never parses the text itself.
"""

from __future__ import annotations

import re
from typing import Any, Dict, List

DEFAULT_LABEL_NAME = "chief-queue"
# GitHub refuses a label name longer than this.
MAX_LABEL_NAME = 50
MAX_SCHEDULES = 20
SCHEDULE_EVERY = ("daily", "mon", "tue", "wed", "thu", "fri", "sat", "sun")

_HHMM = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")
_REF = re.compile(r"^[A-Za-z0-9._-]+#[1-9]\d*$")


def parse_schedule_line(line: str) -> Dict[str, str]:
    """One schedule line as ``{every, at, ref, brief}``, or a ValueError naming it."""
    parts = line.split(None, 3)
    if len(parts) < 3:
        raise ValueError(f"schedule {line!r} needs <every> <HH:MM> <repo>#<N>")
    every, at, ref = parts[0].lower(), parts[1], parts[2]
    if every not in SCHEDULE_EVERY:
        raise ValueError(f"schedule {line!r}: '{parts[0]}' is not daily or a weekday (mon..sun)")
    if not _HHMM.match(at):
        raise ValueError(f"schedule {line!r}: '{at}' is not a 24-hour HH:MM time")
    if not _REF.match(ref):
        raise ValueError(f"schedule {line!r}: '{ref}' is not an issue ref like repo#12")
    return {"every": every, "at": at, "ref": ref, "brief": parts[3].strip() if len(parts) > 3 else ""}


def _canonical(entry: Dict[str, str]) -> str:
    return " ".join(p for p in (entry["every"], entry["at"], entry["ref"], entry["brief"]) if p)


def checked_schedules(raw: Any) -> List[str]:
    """The schedule lines from Settings, normalised and once each; a ValueError
    for anything else, so a typo is refused rather than silently never firing."""
    if not isinstance(raw, list) or not all(isinstance(line, str) for line in raw):
        raise ValueError("chief_trigger_schedules must be a list of lines")
    lines = [_canonical(parse_schedule_line(line)) for line in raw if line.strip()]
    lines = list(dict.fromkeys(lines))
    if len(lines) > MAX_SCHEDULES:
        raise ValueError(f"chief_trigger_schedules holds at most {MAX_SCHEDULES} entries")
    return lines


def check_chief_triggers(cfg: object) -> None:
    """Raise ValueError unless the label name and every schedule line are usable."""
    name = getattr(cfg, "chief_trigger_label_name")
    if not name or name != name.strip() or len(name) > MAX_LABEL_NAME or "\n" in name:
        raise ValueError(
            f"chief_trigger_label_name must be a label name of 1 to {MAX_LABEL_NAME} "
            f"characters with no surrounding spaces; got {name!r}"
        )
    checked_schedules(getattr(cfg, "chief_trigger_schedules"))


def chief_triggers_config(cfg: object) -> Dict[str, Any]:
    """The triggers as Settings reads them from ``GET /api/config``: the lines as stored."""
    return {
        "chief_trigger_label": getattr(cfg, "chief_trigger_label"),
        "chief_trigger_label_name": getattr(cfg, "chief_trigger_label_name"),
        "chief_trigger_ci": getattr(cfg, "chief_trigger_ci"),
        "chief_trigger_schedule": getattr(cfg, "chief_trigger_schedule"),
        "chief_trigger_schedules": list(getattr(cfg, "chief_trigger_schedules")),
    }


def chief_triggers_payload(cfg: object) -> Dict[str, Any]:
    """The triggers as the chief reads them: switches, label and parsed schedules."""
    return {
        "trigger_label": getattr(cfg, "chief_trigger_label"),
        "trigger_label_name": getattr(cfg, "chief_trigger_label_name"),
        "trigger_ci": getattr(cfg, "chief_trigger_ci"),
        "trigger_schedule": getattr(cfg, "chief_trigger_schedule"),
        "trigger_schedules": [
            parse_schedule_line(line) for line in getattr(cfg, "chief_trigger_schedules")
        ],
    }

"""Read the fleet chief's plan file for the Board's "Chief's plan" card.

The chief records its lanes, its queue and what waits on the owner in
``~/.claude/hooks/state/chief-plan.json`` (format v1, written only through
fleet-config's ``chief_ops.py plan`` helper). This module is the app's reader,
and it is tolerant by contract: unknown fields are dropped, a missing file or
a plan with no rows, lanes or questions is ``empty``, and anything it
cannot trust is ``unreadable`` — never an exception, never an error toast. Status values pass through
unvalidated; the card shows an unknown one as a neutral chip.

A ``waiting_on_roberto`` item is one of the chief's questions for the Board's
answer sheet. Beyond v1's ``text`` and ``ref`` it may carry the
additive fields ``id``, ``repo``, ``question``, ``detail``, ``recommendation``,
``options``, ``multi`` and ``asked_at`` (a ``YYYY-MM-DD`` date, blank when
absent or malformed so no date is invented). A field of the wrong type is
dropped on its own, never failing the item, and named in the item's
``unreadable`` list (absent when there is none), and an old text-only item reads as a free-text
question. A ``ref`` shaped ``repo#N`` (or ``#N`` beside a ``repo``) gains a
``ref_url`` on the configured GitHub owner; any other ref stays plain text.
Queue rows gain a ``ref_url`` the same way, and lanes from their ``item``: the card's rows open that issue on a tap.

Lane and queue rows may carry an optional ``model`` (``opus`` | ``sonnet``). It passes through unvalidated for the card's quiet text; anything but
a string reads as blank. A queue row may also carry ``trigger`` (``label`` | ``ci`` |
``schedule``), the event that queued it without anyone asking, read the same way.
So are a held row's ``reason`` (why), ``clears`` (the condition that releases it)
and ``live`` (that condition's state as of the last plan write, starting with
``unknown`` when it could not be read). A ``queued`` row whose ``brief`` is
blank or not a string carries ``no_brief: true``.

Finished rows (merged or closed) are read as ``history``, never as ``queue``.
A file no writer has touched since the writer began moving them still holds them
in ``queue``, so a row's status decides, not the list it sits in. A finished
row may carry ``closed_at`` (UTC ISO 8601), blank when the writer set none.
"""

from __future__ import annotations

import json
import logging
import re
from pathlib import Path
from typing import Any, Dict, List, Mapping, Sequence

from src.chief.hook_state import NEEDS_FLEET_CONFIG, missing_note
from src.chief.planning.queue_status import FINISHED, QueueStatus, queue_status

logger = logging.getLogger(__name__)

SUPPORTED_VERSION = 1

_LANE_FIELDS = ("repo", "session", "item", "status", "model")
_QUEUE_FIELDS = (
    "repo", "ref", "title", "status", "note", "model", "trigger", "reason", "clears", "live",
    "closed_at", "brief",
)
# What the backlog buckets read off a queue row: the card above has no use
# for why a row is parked or what it waits for.
_INDEX_QUEUE_FIELDS = ("repo", "ref", "status", "kind", "blocked_by", "after")
# What the chief tick reads off a stored follow-up; the card shows none of it.
_REMINDER_FIELDS = ("id", "ref", "when", "set_at", "fired_at")
_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
_WAITING_FIELDS = ("text", "ref", "repo", "detail", "recommendation")
# Read only when the chief wrote a string: a number here is a wrong type, not
# a label to show.
_STRING_ONLY_FIELDS = frozenset(
    {"model", "trigger", "reason", "clears", "live", "closed_at", "brief"}
)
MAX_OPTIONS = 4
_REF = re.compile(r"^([A-Za-z0-9._-]*)#(\d+)$")


def _text(value: Any) -> str:
    """A field as one line of text; anything that isn't a scalar is blank."""
    if isinstance(value, bool) or not isinstance(value, (str, int, float)):
        return ""
    return " ".join(str(value).split())


def _field(entry: Mapping[str, Any], name: str) -> str:
    """One row field as text; a string-only field of any other type is blank."""
    value = entry.get(name)
    if name in _STRING_ONLY_FIELDS and not isinstance(value, str):
        return ""
    return _text(value)


def _rows(value: Any, fields: Sequence[str]) -> List[Dict[str, str]]:
    """The dict entries of a list, each cut down to ``fields``."""
    if not isinstance(value, list):
        return []
    return [
        {name: _field(entry, name) for name in fields}
        for entry in value
        if isinstance(entry, Mapping)
    ]


def _mark_briefless(rows: List[Dict[str, Any]]) -> None:
    """Flag each ``queued`` row with no brief as ``no_brief``: nothing can
    start it. The brief is a path on this machine, so it is not passed on."""
    for row in rows:
        if not row.pop("brief") and queue_status(row) is QueueStatus.QUEUED:
            row["no_brief"] = True


def _wrong_type(value: Any) -> bool:
    """Whether a text field holds something that is there but is not text."""
    return value is not None and (isinstance(value, bool) or not isinstance(value, (str, int, float)))


def _unreadable(entry: Mapping[str, Any], item: Mapping[str, Any]) -> List[str]:
    """The question's fields the chief wrote and this reader had to drop, for a
    reader that must tell "not written" from "not read"."""
    dropped = [name for name in (*_WAITING_FIELDS, "id", "question") if _wrong_type(entry.get(name))]
    if entry.get("asked_at") not in (None, "") and not item["asked_at"]:
        dropped.append("asked_at")
    if entry.get("options") is not None and not isinstance(entry["options"], list):
        dropped.append("options")
    if entry.get("multi") is not None and not isinstance(entry["multi"], bool):
        dropped.append("multi")
    return dropped


def _options(value: Any) -> List[Dict[str, Any]]:
    """An item's choices: the first :data:`MAX_OPTIONS` entries with a label."""
    if not isinstance(value, list):
        return []
    options = [
        {
            "label": _text(entry.get("label")),
            "description": _text(entry.get("description")),
            "recommended": entry.get("recommended") is True,
            **({"unreadable": ["description"]} if _wrong_type(entry.get("description")) else {}),
        }
        for entry in value
        if isinstance(entry, Mapping) and _text(entry.get("label"))
    ]
    return options[:MAX_OPTIONS]


def ref_url(ref: str, repo: str, owner: str) -> str:
    """The GitHub link for a ``repo#N`` ref, or ``""`` when it isn't one."""
    match = _REF.match(ref)
    repo = (match.group(1) or repo) if match else ""
    if not (match and repo and owner):
        return ""
    return f"https://github.com/{owner}/{repo}/issues/{match.group(2)}"


def _waiting(value: Any, owner: str) -> List[Dict[str, Any]]:
    """The questions waiting on the owner, each read field by field.

    ``question`` falls back to ``text``, so an old item still has a line to
    ask. A missing ``id`` stays blank: the sheet keys that item on its
    position, and the message it sends quotes only ids the chief wrote.
    """
    if not isinstance(value, list):
        return []
    items: List[Dict[str, Any]] = []
    for entry in value:
        if not isinstance(entry, Mapping):
            continue
        item: Dict[str, Any] = {name: _text(entry.get(name)) for name in _WAITING_FIELDS}
        item["id"] = _text(entry.get("id"))
        asked_at = _text(entry.get("asked_at"))
        item["asked_at"] = asked_at if _DATE.fullmatch(asked_at) else ""
        item["question"] = _text(entry.get("question")) or item["text"]
        item["options"] = _options(entry.get("options"))
        item["multi"] = entry.get("multi") is True
        item["ref_url"] = ref_url(item["ref"], item["repo"], owner)
        dropped = _unreadable(entry, item)
        if dropped:
            item["unreadable"] = dropped
        items.append(item)
    return items


def _load_plan(path: Path) -> Dict[str, Any] | str:
    """The plan document as a dict, or the state ``"empty"`` / ``"unknown"`` / ``"unreadable"``.

    ``empty`` is no file in a folder fleet-config made; ``unknown`` is no folder
    at all, so this PC has no fleet-config and no plan could ever have been
    written; ``unreadable`` is a file that can't be read, isn't JSON, isn't an
    object, or names a version other than :data:`SUPPORTED_VERSION`.
    """
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return "unknown" if missing_note(path, folder_only=True) else "empty"
    except (OSError, UnicodeDecodeError) as exc:
        logger.warning("⚠️ chief plan unreadable: %s", exc.__class__.__name__)
        return "unreadable"
    try:
        data = json.loads(raw)
    except ValueError:
        logger.warning("⚠️ chief plan is not valid JSON")
        return "unreadable"
    if not isinstance(data, dict) or data.get("version") != SUPPORTED_VERSION:
        logger.warning("⚠️ chief plan has an unsupported shape or version")
        return "unreadable"
    return data


def read_chief_plan(path: Path, github_owner: str = "") -> Dict[str, Any]:
    """The plan as ``{"state": "ok", ...}``, or ``{"state": "empty"}`` /
    ``{"state": "unreadable"}``. ``github_owner`` resolves question and
    queue-row refs to links; without it they stay plain text.

    ``empty``: no file, or no rows (live or finished), lanes or questions. ``unreadable``: see
    :func:`_load_plan`.
    """
    data = _load_plan(path)
    if data == "unknown":
        return {"state": "unknown", "note": NEEDS_FLEET_CONFIG}
    if isinstance(data, str):
        return {"state": data}
    rows = _rows(data.get("queue"), _QUEUE_FIELDS) + _rows(data.get("history"), _QUEUE_FIELDS)
    queue = [row for row in rows if queue_status(row) not in FINISHED]
    history = [row for row in rows if queue_status(row) in FINISHED]
    lanes = _rows(data.get("lanes"), _LANE_FIELDS)
    waiting = _waiting(data.get("waiting_on_roberto"), github_owner)
    # A chief with nothing queued is exactly when it asks what to work on, so
    # a question or a lane alone keeps the plan readable.
    if not (rows or lanes or waiting):
        return {"state": "empty"}
    _mark_briefless(rows)
    for row in rows:
        row["ref_url"] = ref_url(row["ref"], row["repo"], github_owner)
    for lane in lanes:
        lane["ref_url"] = ref_url(lane["item"], lane["repo"], github_owner)
    return {
        "state": "ok",
        "updated_at": _text(data.get("updated_at")),
        "lanes": lanes,
        "queue": queue,
        "history": history,
        "waiting_on_roberto": waiting,
    }


def read_plan_index(path: Path) -> Dict[str, Any]:
    """The plan's lanes, queue and question refs for the backlog buckets, and
    its ``reminders`` for the chief tick.

    Unlike :func:`read_chief_plan` it never reports ``empty``: an empty plan
    is ``ok`` with empty lists. ``state`` is ``ok``
    (a readable plan, missing file included: no plan is a known answer),
    or ``unreadable`` / ``unknown`` (no fleet-config folder), which the buckets
    show as unknown. ``reminders`` is
    ``None`` when the plan carries the field as something other than a list.
    """
    data = _load_plan(path)
    if data in ("unreadable", "unknown"):
        return {"state": data, "lanes": [], "queue": [], "waiting": [], "reminders": []}
    if isinstance(data, str):
        return {"state": "ok", "lanes": [], "queue": [], "waiting": [], "reminders": []}
    reminders = data.get("reminders", [])
    return {
        "state": "ok",
        "lanes": _rows(data.get("lanes"), _LANE_FIELDS),
        "queue": _rows(data.get("queue"), _INDEX_QUEUE_FIELDS),
        "waiting": _rows(data.get("waiting_on_roberto"), ("ref", "repo")),
        "reminders": _rows(reminders, _REMINDER_FIELDS) if isinstance(reminders, list) else None,
    }

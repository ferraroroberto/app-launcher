"""Calendar events as plain records, and the marker that says the fleet made one."""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

# --------------------------------------------------------------- the marker

#: Private extended property on every event the fleet creates. Private means it
#: lives on this calendar's copy only, and no person can type it into an event.
MARKER_KEY = "fleet_event"
MARKER_VALUE = "1"
#: Which app created the event.
APP_KEY = "fleet_app"
#: Pass as ``private_extended_property`` to list only events the fleet created.
MARKER_FILTER = f"{MARKER_KEY}={MARKER_VALUE}"


class MarkerGuardError(RuntimeError):
    """A delete was asked for on an event the fleet did not create. Nothing was deleted."""


class BackupFailedError(RuntimeError):
    """The pre-delete backup could not be written, so nothing was deleted."""


def private_properties(resource: Mapping[str, Any]) -> dict[str, str]:
    """``extendedProperties.private`` as a plain map; a malformed node is an empty one."""
    node = resource.get("extendedProperties")
    private = node.get("private") if isinstance(node, Mapping) else None
    if not isinstance(private, Mapping):
        return {}
    return {str(key): str(value) for key, value in private.items()}


def carries_marker(resource: Mapping[str, Any]) -> bool:
    """True only for an event resource that carries the fleet marker."""
    return private_properties(resource).get(MARKER_KEY) == MARKER_VALUE


def with_marker(event: Mapping[str, Any], *, app: str) -> dict[str, Any]:
    """A copy of ``event`` carrying the fleet marker, its other properties kept."""
    if not app.strip():
        raise ValueError("the app creating an event must be named")
    node = event.get("extendedProperties")
    extended = dict(node) if isinstance(node, Mapping) else {}
    extended["private"] = {**private_properties(event), MARKER_KEY: MARKER_VALUE, APP_KEY: app}
    return {**event, "extendedProperties": extended}


def require_marker(resource: Mapping[str, Any], *, event_id: str | None = None) -> str:
    """The event's id, or :class:`MarkerGuardError` when the fleet did not create it.

    With ``event_id`` the resource must also *be* that event: checking the marker
    on one event and deleting another would guard nothing.
    """
    found = str(resource.get("id") or "")
    if not found:
        raise MarkerGuardError("refusing to delete a calendar event with no id")
    if event_id is not None and found != event_id:
        raise MarkerGuardError(f"refusing to delete event {event_id!r}: Google returned event {found!r}")
    if not carries_marker(resource):
        raise MarkerGuardError(f"refusing to delete event {found!r}: the fleet did not create it (no {MARKER_FILTER})")
    return found


# --------------------------------------------------------------- backups

_UNSAFE_FILENAME = re.compile(r"[^A-Za-z0-9._-]+")


def _safe_component(value: str) -> str:
    return _UNSAFE_FILENAME.sub("_", value).strip("._")[:80] or "unknown"


def backup_path(root: Path, *, calendar_id: str, event_id: str, now: datetime) -> Path:
    """``<root>/<day>/<calendar>-<event>-<time>.json``, in UTC."""
    moment = now.astimezone(timezone.utc)
    name = f"{_safe_component(calendar_id)}-{_safe_component(event_id)}-{moment:%H%M%S%f}.json"
    return root / f"{moment:%Y-%m-%d}" / name


def write_backup(path: Path, resource: Mapping[str, Any]) -> None:
    """Save the whole event and read it back; raises :class:`BackupFailedError` otherwise.

    Raising is what keeps the order: the delete that follows cannot run without it.
    An existing backup is never overwritten.
    """
    text = json.dumps(resource, ensure_ascii=False, indent=2, sort_keys=True)
    try:
        # runtime-write-exempt: caller-supplied backup folder, outside the code tree by contract
        path.parent.mkdir(parents=True, exist_ok=True)
        # runtime-write-exempt: caller-supplied backup folder, outside the code tree by contract
        with path.open("x", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
        saved = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise BackupFailedError(f"the event was not deleted: no backup written ({type(exc).__name__})") from exc
    if saved != resource:
        raise BackupFailedError("the event was not deleted: its backup did not read back as written")


# --------------------------------------------------------------- normalization


@dataclass(frozen=True)
class CalendarEvent:
    """One calendar event, free of Google's shapes.

    ``start`` and ``end`` are timezone-aware; an all-day event has both at local
    midnight. ``extended_private`` carries the private properties as they are.
    """

    event_id: str
    calendar_id: str
    summary: str
    location: str
    description: str
    start: datetime
    end: datetime
    all_day: bool
    video_link: str | None
    status: str
    extended_private: dict[str, str] = field(default_factory=dict)


_VIDEO_HINTS = ("meet.google.com", "zoom.us", "teams.microsoft.com", "teams.live.com")


def _parse_boundary(node: Mapping[str, Any]) -> tuple[datetime, bool]:
    raw_datetime = node.get("dateTime")
    if raw_datetime:
        return datetime.fromisoformat(str(raw_datetime).replace("Z", "+00:00")), False
    raw_date = node.get("date")
    if raw_date:
        day = date.fromisoformat(str(raw_date))
        # An all-day event has no timezone in the API; local midnight keeps it
        # comparable with timed events.
        return datetime(day.year, day.month, day.day).astimezone(), True
    raise ValueError("calendar event boundary has neither dateTime nor date")


def _video_link(raw: Mapping[str, Any]) -> str | None:
    if raw.get("hangoutLink"):
        return str(raw["hangoutLink"])
    for entry in (raw.get("conferenceData") or {}).get("entryPoints") or []:
        uri = str(entry.get("uri") or "")
        if any(hint in uri for hint in _VIDEO_HINTS):
            return uri
    text = f"{raw.get('location') or ''} {raw.get('description') or ''}".lower()
    # Present, but not extractable to a clean URL.
    return "video-link" if any(hint in text for hint in _VIDEO_HINTS) else None


def normalize_event(raw: Mapping[str, Any], *, calendar_id: str) -> CalendarEvent:
    """One Calendar API v3 event resource as a :class:`CalendarEvent`."""
    event_id = str(raw.get("id") or "")
    if not event_id:
        raise ValueError("calendar event has no id")
    start, start_all_day = _parse_boundary(raw.get("start") or {})
    end, end_all_day = _parse_boundary(raw.get("end") or {})
    return CalendarEvent(
        event_id=event_id,
        calendar_id=calendar_id,
        summary=str(raw.get("summary") or "").strip(),
        location=str(raw.get("location") or "").strip(),
        description=str(raw.get("description") or "").strip(),
        start=start,
        end=end,
        all_day=start_all_day or end_all_day,
        video_link=_video_link(raw),
        status=str(raw.get("status") or "confirmed"),
        extended_private=private_properties(raw),
    )

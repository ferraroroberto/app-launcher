"""Voice connector time: the owner's use of the launcher through a vendor's
voice mode, a usage surface of its own beside Screen time.

The voice connector (``src/voice_connector/``) does the work while the owner
talks, so none of it reaches the vendored usage log. Its call log
(``webapp/voice-connector.log``) already holds one line per call with surface
``voice-connector``, the vendor, the tool, ``start`` and ``end``, and the call's
request and answer text. This module reads only the times and the vendor from
it; the text never leaves that file. The rules:

1. A line counts when it names a tool. A request refused at the gate (tool
   ``-``) was never the owner's use.
2. A call spans ``start`` to ``end``. A line written before those fields
   existed spans ``time`` minus ``duration_ms`` to ``time``.
3. Calls less than :data:`IDLE_GAP` apart join one stretch, which counts from
   its first start to its last end: the owner talking between tool calls is
   use, and a long ``wait_for_reply`` counts once. A lone call counts its own
   length; nothing is padded, as in Screen time.
4. The total is the union of every vendor's stretches; each vendor's figure
   is its own stretches, so vendor figures may sum to more than the total.
5. Time is split at host-local midnight; the day is the local date.

The task-os export (:mod:`src.usage.export`) adds this time to each day's
Screen time entry, less any minute already counted as screen time.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

from src.voice_connector.guard.call_log import NONE

logger = logging.getLogger(__name__)

#: Calls closer than this join one stretch of use (rule 3).
IDLE_GAP = timedelta(minutes=5)

Span = Tuple[datetime, datetime]


@dataclass(frozen=True)
class Call:
    """One counted call: when it ran, in UTC, and for which vendor."""

    start: datetime
    end: datetime
    vendor: str


def _moment(value: object) -> Optional[datetime]:
    if not isinstance(value, str):
        return None
    try:
        moment = datetime.fromisoformat(value)
    except ValueError:
        return None
    return moment.astimezone(timezone.utc) if moment.tzinfo else None


def parse_call(entry: Any) -> Optional[Call]:
    """One call log line → a :class:`Call`, or ``None`` when it does not count
    (rules 1 and 2)."""
    if not isinstance(entry, dict) or entry.get("tool") in (None, "", NONE):
        return None
    end = _moment(entry.get("end")) or _moment(entry.get("time"))
    if end is None:
        return None
    start = _moment(entry.get("start"))
    if start is None:
        try:
            start = end - timedelta(milliseconds=max(0.0, float(entry.get("duration_ms") or 0)))
        except (TypeError, ValueError):
            start = end
    return Call(min(start, end), end, str(entry.get("vendor") or NONE))


def read_calls(path: Path) -> List[Call]:
    """Every counted call in the log at ``path``; ``[]`` before the first call.
    A file that exists and cannot be read raises :class:`OSError`: no voice
    time is not the same as unknown voice time."""
    calls: List[Call] = []
    try:
        handle = open(path, encoding="utf-8", errors="replace")
    except FileNotFoundError:
        return calls
    with handle:
        for raw in handle:
            try:
                call = parse_call(json.loads(raw))
            except ValueError:
                continue
            if call is not None:
                calls.append(call)
    return calls


def stretches(calls: Iterable[Call], idle_gap: timedelta = IDLE_GAP) -> List[Span]:
    """The calls joined into stretches of use (rule 3), in time order."""
    spans: List[List[datetime]] = []
    for call in sorted(calls, key=lambda c: c.start):
        if spans and call.start - spans[-1][1] < idle_gap:
            spans[-1][1] = max(spans[-1][1], call.end)
        else:
            spans.append([call.start, call.end])
    return [(a, b) for a, b in spans]


def local_midnight(day: date) -> datetime:
    """The start of ``day`` in host-local time, as UTC (rule 5)."""
    return datetime.combine(day, time()).astimezone(timezone.utc)


def clip_spans(spans: Iterable[Span], since: datetime, until: datetime) -> List[Span]:
    """``spans`` cut to ``[since, until)``; empty pieces dropped."""
    return [(max(a, since), min(b, until)) for a, b in spans if min(b, until) > max(a, since)]


def day_spans(spans: Iterable[Span], day: date, until: Optional[datetime] = None) -> List[Span]:
    """``spans`` within the local ``day``, and before ``until`` when given."""
    end = local_midnight(day + timedelta(days=1))
    return clip_spans(spans, local_midnight(day), min(end, until) if until else end)


def span_minutes(spans: Iterable[Span]) -> float:
    return sum((b - a).total_seconds() for a, b in spans) / 60


def voice_time(calls: List[Call], days: List[date], until: Optional[datetime] = None) -> Dict[str, Any]:
    """Voice minutes for each local day in ``days`` (consecutive) and for the
    whole window, in total and per vendor (rule 4); nothing after ``until``."""
    total = stretches(calls)
    vendors = sorted({c.vendor for c in calls})
    per_vendor = {v: stretches(c for c in calls if c.vendor == v) for v in vendors}
    series = []
    for day in days:
        by_vendor = {v: round(span_minutes(day_spans(s, day, until)), 1) for v, s in per_vendor.items()}
        series.append({
            "day": day.isoformat(),
            "minutes": round(span_minutes(day_spans(total, day, until)), 1),
            "by_vendor": {v: m for v, m in by_vendor.items() if m > 0},
        })
    window_vendor: Dict[str, float] = {}
    for row in series:
        for vendor, minutes in row["by_vendor"].items():
            window_vendor[vendor] = round(window_vendor.get(vendor, 0.0) + minutes, 1)
    return {
        "total_minutes": round(sum(row["minutes"] for row in series), 1),
        "by_vendor": dict(sorted(window_vendor.items(), key=lambda kv: (-kv[1], kv[0]))),
        "days_series": series,
    }

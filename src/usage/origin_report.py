"""The Usage sheet's figures: each scope counted on its own, never summed.

For every scope (you, chief and lanes, jobs and tests): the sessions it
opened (total, a daily average, the phone's share, the busiest hours), what it
used most, and its page activity. Rows with no known origin are counted apart,
so nothing is dropped and nothing is handed to the owner.
"""

from __future__ import annotations

import sqlite3
from collections import Counter
from datetime import date, datetime, tzinfo
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from src.usage.origin import SCOPES, UNKNOWN
from src.usage.origin_log import has_table, open_scoped
from src.usage_log import format_ts, local_window, open_read_only

#: The tabs, in the order the sheet shows them.
TAB_SCOPES: Tuple[str, ...] = ("you", "lanes", "scripted")

#: ``(id, event kind, ids counted)`` for "Most used": the Board answer sheet's
#: Done, a message that was sent, and an opening of the Apps tab.
MOST_USED: Tuple[Tuple[str, str, Tuple[str, ...]], ...] = (
    ("board-answers", "tap", ("chief-answers.done",)),
    ("chat", "tap", ("feat.send.typed", "feat.send.dictated")),
    ("apps", "view", ("apps",)),
)

_PEAK_HOURS = 3
#: The device class "on the phone" counts; a tablet is not one.
_PHONE = "phone"


def _local_day(ts: str, tz: Optional[tzinfo]) -> date:
    return datetime.fromisoformat(ts.replace("Z", "+00:00")).astimezone(tz).date()


def _peak_hours(opens: List[Tuple[str, str, str]], tz: Optional[tzinfo]) -> List[int]:
    """The local hours with the most opens, busiest first, then earliest."""
    hours = Counter(
        datetime.fromisoformat(ts.replace("Z", "+00:00")).astimezone(tz).hour
        for ts, _, _ in opens
    )
    ranked = sorted(hours.items(), key=lambda kv: (-kv[1], kv[0]))
    return [hour for hour, _ in ranked[:_PEAK_HOURS]]


def _sessions(
    opens: List[Tuple[str, str, str]], covered: int, tz: Optional[tzinfo]
) -> Dict[str, Any]:
    total = len(opens)
    phone = sum(1 for _, _, device in opens if device == _PHONE)
    return {
        "total": total,
        "per_day": round(total / covered, 1),
        "phone_share": round(phone / total, 2) if total else None,
        "peak_hours": _peak_hours(opens, tz),
        "by_origin": dict(Counter(origin for _, origin, _ in opens)),
    }


def _activity(conn: Optional[sqlite3.Connection], since: str) -> Dict[str, Any]:
    """Page visits, views and taps from a scoped connection's ``events``."""
    if conn is None:
        return {"visits": 0, "views": 0, "taps": 0, "events": 0}
    visits, views, taps, events = conn.execute(
        "SELECT COUNT(DISTINCT session_id), COALESCE(SUM(kind = 'view'), 0),"
        " COALESCE(SUM(kind = 'tap'), 0), COUNT(*) FROM events WHERE ts >= ?",
        (since,),
    ).fetchone()
    return {"visits": visits, "views": views, "taps": taps, "events": events}


def _most_used(
    conn: Optional[sqlite3.Connection], since: str, covered: int
) -> List[Dict[str, Any]]:
    counts: Dict[Tuple[str, str], int] = {}
    if conn is not None:
        rows = conn.execute(
            "SELECT kind, CASE kind WHEN 'view' THEN view_id ELSE control_id END, COUNT(*)"
            " FROM events WHERE ts >= ? AND kind IN ('view', 'tap') GROUP BY 1, 2",
            (since,),
        )
        counts = {(kind, ident): n for kind, ident, n in rows}
    result = []
    for key, kind, idents in MOST_USED:
        total = sum(counts.get((kind, ident), 0) for ident in idents)
        result.append({"id": key, "total": total, "per_day": round(total / covered, 1)})
    return result


def _opens(db_path: Path, since: str, until: str) -> Tuple[List[Tuple[str, str, str]], Optional[str]]:
    """``(ts, origin, device)`` for the window's session opens, and the oldest
    timestamp the file holds any origin for (``None`` when it holds none)."""
    conn = open_read_only(db_path)
    try:
        opens: List[Tuple[str, str, str]] = []
        first: List[str] = []
        if has_table(conn, "session_opens"):
            opens = conn.execute(
                "SELECT ts, origin, device_class FROM session_opens WHERE ts >= ? AND ts <= ?",
                (since, until),
            ).fetchall()
            first.append(conn.execute("SELECT MIN(ts) FROM session_opens").fetchone()[0])
        if has_table(conn, "event_origins"):
            first.append(conn.execute(
                "SELECT MIN(e.ts) FROM events AS e JOIN event_origins AS o ON o.event_id = e.id"
            ).fetchone()[0])
        return opens, min((ts for ts in first if ts), default=None)
    finally:
        conn.close()


def origin_report(
    db_path: Path,
    days: int,
    *,
    now: Optional[datetime] = None,
    tz: Optional[tzinfo] = None,
) -> Dict[str, Any]:
    """The report over the last ``days`` local days.

    A daily average divides by the days origins have been recorded within the
    window, so the first week after the change is not spread over a month.
    """
    since_at, until_at = local_window(days, tz, now=now)
    since, until = format_ts(since_at), format_ts(until_at)
    exists = db_path.is_file()
    opens, counting_since = _opens(db_path, since, until) if exists else ([], None)
    covered = days
    first_day = None
    if counting_since is not None:
        first_day = _local_day(counting_since, tz)
        covered = max(1, min(days, (until_at.astimezone(tz).date() - first_day).days + 1))

    scopes: Dict[str, Any] = {}
    unknown_events = 0
    for scope in (*TAB_SCOPES, UNKNOWN):
        mine = [row for row in opens if row[1] in SCOPES[scope]]
        conn = open_scoped(db_path, scope) if exists else None
        try:
            activity = _activity(conn, since)
            if scope == UNKNOWN:
                unknown_events = activity["events"]
                continue
            scopes[scope] = {
                "sessions": _sessions(mine, covered, tz),
                "most_used": _most_used(conn, since, covered),
                "activity": activity,
            }
        finally:
            if conn is not None:
                conn.close()

    return {
        "days": days,
        "covered_days": covered,
        "counting_since": first_day.isoformat() if first_day else None,
        "log_exists": exists,
        "scopes": scopes,
        "unknown": {
            "events": unknown_events,
            "sessions_opened": sum(1 for row in opens if row[1] in SCOPES[UNKNOWN]),
        },
    }

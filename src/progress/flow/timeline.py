"""An issue's life joined to its lanes: opened, lane started, closed, and the time between.

The join is ``repo#issue``: nothing records which lane produced which PR, so a
lane is matched to an issue by number only. An issue without a lane reads
``started_at`` None with the page saying so; before the lane log began it is
not known whether there was one.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple

from src.progress.flow import store

MERGED = "merged"
CLOSED = "closed"
NOT_PLANNED = "not_planned"
DUPLICATE = "duplicate"
OPEN = "open"
OUTCOMES = (MERGED, CLOSED, NOT_PLANNED, DUPLICATE, OPEN)

# The chief's dispatch and the lane's own marker are the same lane when this close.
_SAME_LANE = timedelta(hours=2)

IssueKey = Tuple[str, int]


@dataclass(frozen=True)
class Lane:
    repo: str
    issue: int
    start: datetime
    end: Optional[datetime]


@dataclass(frozen=True)
class Issue:
    repo: str
    number: int
    title: str
    url: str
    created: datetime
    closed: Optional[datetime]
    outcome: str
    pr: Optional[int]
    started: Optional[datetime]

    def hours(self) -> Dict[str, Optional[float]]:
        """``wait`` opened to lane start, ``work`` lane start to close, ``total`` opened to close."""
        return {
            "wait": _hours(self.created, self.started),
            "work": _hours(self.started, self.closed),
            "total": _hours(self.created, self.closed),
        }


def _hours(start: Optional[datetime], end: Optional[datetime]) -> Optional[float]:
    if start is None or end is None or end < start:
        return None
    return round((end - start).total_seconds() / 3600, 2)


def _when(text: Optional[str]) -> Optional[datetime]:
    return store.parse(text) if text else None


def outcome(row: Dict[str, Any]) -> str:
    """How the issue stands; ``closed`` is completed with no merged PR that GitHub links to it."""
    if not row["closed_at"]:
        return OPEN
    if row["reason"] == "NOT_PLANNED":
        return NOT_PLANNED
    if row["reason"] == "DUPLICATE":
        return DUPLICATE
    return MERGED if row["pr"] else CLOSED


def build_lanes(rows: List[Dict[str, Any]], issues: List[Dict[str, Any]], now: datetime) -> List[Lane]:
    """One entry per lane, a chief dispatch dropped when the lane log has the same lane.

    A dispatch with no logged end is running while its issue is open and the
    chief still lists it, ended with its issue once that closed, and otherwise
    has no known end.
    """
    closed = {(r["repo"], r["number"]): _when(r["closed_at"]) for r in issues}
    logged: Dict[IssueKey, List[Lane]] = {}
    for row in rows:
        if row["source"] == store.LANE_LOG:
            lane = Lane(row["repo"], row["issue"], store.parse(row["started_at"]), _when(row["ended_at"]))
            logged.setdefault((lane.repo, lane.issue), []).append(lane)
    found = [lane for group in logged.values() for lane in group]
    for row in rows:
        if row["source"] != store.CHIEF_MAP:
            continue
        key, start = (row["repo"], row["issue"]), store.parse(row["started_at"])
        if any(abs(lane.start - start) <= _SAME_LANE or (lane.end and lane.start <= start <= lane.end)
               for lane in logged.get(key, [])):
            continue
        end = closed.get(key)
        if end is None and row["listed"] and key in closed:
            end = now
        found.append(Lane(*key, start, end if end and end >= start else None))
    return sorted(found, key=lambda lane: lane.start)


def build_issues(rows: List[Dict[str, Any]], lanes: List[Lane]) -> List[Issue]:
    first: Dict[IssueKey, datetime] = {}
    for lane in lanes:  # sorted by start, so the first one seen is the earliest
        first.setdefault((lane.repo, lane.issue), lane.start)
    return [
        Issue(
            repo=row["repo"], number=row["number"], title=row["title"], url=row["url"],
            created=store.parse(row["created_at"]), closed=_when(row["closed_at"]),
            outcome=outcome(row), pr=row["pr"], started=first.get((row["repo"], row["number"])),
        )
        for row in rows
    ]


def last_event(issue: Issue) -> datetime:
    return max(moment for moment in (issue.created, issue.started, issue.closed) if moment)


def page(
    issues: List[Issue], start: datetime, end: datetime, *,
    outcome_is: Optional[str], repo: Optional[str], offset: int, limit: int,
) -> Dict[str, Any]:
    """The issues opened, started or closed in the window, the latest first."""
    def touched(issue: Issue) -> bool:
        return any(m is not None and start <= m < end for m in (issue.created, issue.started, issue.closed))

    chosen = [i for i in issues if touched(i) and (not repo or i.repo == repo)]
    counts = {name: sum(i.outcome == name for i in chosen) for name in OUTCOMES}
    if outcome_is:
        chosen = [i for i in chosen if i.outcome == outcome_is]
    chosen.sort(key=lambda i: (last_event(i), i.repo, i.number), reverse=True)
    return {
        "total": len(chosen),
        "counts": counts,
        "issues": [
            {
                "repo": i.repo, "number": i.number, "title": i.title, "url": i.url, "outcome": i.outcome, "pr": i.pr,
                "opened_at": store.stamp(i.created),
                "started_at": store.stamp(i.started) if i.started else None,
                "closed_at": store.stamp(i.closed) if i.closed else None,
                "hours": i.hours(),
            }
            for i in chosen[offset:offset + limit]
        ],
    }

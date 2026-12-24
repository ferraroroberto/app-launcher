"""What the work-flow rows show over a range: order, rhythm, gaps, parallel repos, focus.

Pure functions over :mod:`~src.progress.flow.timeline` values. A bucket or a
figure with nothing measured is None. Hours and days are this PC's local ones.
"""

from __future__ import annotations

from bisect import bisect_right
from collections import Counter
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, tzinfo
from statistics import median
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple

from src.progress import buckets
from src.progress.flow.timeline import Issue, Lane

POSITION_BINS = 5
MIN_GAP = timedelta(hours=3)
GAPS_LISTED = 5
CONCURRENCY_TOP = 5
# An hour of the day is quiet below this share of the average hour's events.
QUIET_SHARE = 0.25

Stamped = Sequence[datetime]


@dataclass(frozen=True)
class Window:
    """The range as instants: each bucket's edges, and where the data stops (now)."""

    start: datetime
    end: datetime
    edges: Tuple[datetime, ...]
    tz: Optional[tzinfo]

    def holds(self, moment: Optional[datetime]) -> bool:
        return moment is not None and self.start <= moment < self.end

    def bucket(self, moment: datetime) -> int:
        return bisect_right(self.edges, moment) - 1

    def local(self, moment: datetime) -> datetime:
        return moment.astimezone(self.tz)

    def split(self, items: Iterable[Any], when: Callable[[Any], Optional[datetime]]) -> List[List[Any]]:
        """``items`` in the window, grouped by the bucket their moment falls in."""
        groups: List[List[Any]] = [[] for _ in self.edges]
        for item in items:
            moment = when(item)
            if self.holds(moment):
                groups[self.bucket(moment)].append(item)
        return groups


def _midnight(day: date, tz: Optional[tzinfo]) -> datetime:
    naive = datetime.combine(day, time())
    return naive.replace(tzinfo=tz) if tz else naive.astimezone()


def window(first: date, last: date, bucket: str, now: datetime, tz: Optional[tzinfo]) -> Window:
    starts = [max(date.fromisoformat(str(b["start"])), first) for b in buckets.bucket_plan(first, last, bucket)]
    return Window(
        start=_midnight(first, tz), end=min(_midnight(last + timedelta(days=1), tz), now),
        edges=tuple(_midnight(day, tz) for day in starts), tz=tz,
    )


def _median(values: Iterable[Optional[float]]) -> Optional[float]:
    known = [v for v in values if v is not None]
    return round(median(known), 2) if known else None


# ------------------------------------------------------------------ pace

def pace(issues: List[Issue], win: Window) -> Dict[str, Any]:
    """Median hours of each step: a wait counts where the lane started, the rest where the issue closed."""
    started = win.split(issues, lambda i: i.started)
    closed = win.split(issues, lambda i: i.closed)

    def medians(starts: List[Issue], ends: List[Issue]) -> Dict[str, Optional[float]]:
        return {
            "wait": _median(i.hours()["wait"] for i in starts),
            "work": _median(i.hours()["work"] for i in ends),
            "total": _median(i.hours()["total"] for i in ends),
        }

    return {
        **medians([i for group in started for i in group], [i for group in closed for i in group]),
        "trend": [medians(a, b) for a, b in zip(started, closed)],
    }


# ----------------------------------------------------------- queue order

def _position(issue: Issue, peers: List[Issue]) -> Optional[float]:
    """0 = the oldest open issue of its repo when its lane started, 1 = the newest; None when alone."""
    at = issue.started
    older = newer = 0
    for other in peers:
        if other is issue or other.created > at or (other.closed and other.closed <= at):
            continue
        if other.created < issue.created:
            older += 1
        else:
            newer += 1
    return older / (older + newer) if older + newer else None


def queue_order(issues: List[Issue], win: Window) -> Dict[str, Any]:
    """Where in its repo's open set each started issue stood, and how old it was."""
    peers: Dict[str, List[Issue]] = {}
    for issue in issues:
        peers.setdefault(issue.repo, []).append(issue)
    groups = [
        [(_position(i, peers[i.repo]), i.hours()["wait"]) for i in group]
        for group in win.split(issues, lambda i: i.started)
    ]
    picks = [pick for group in groups for pick in group]
    positions = [p for p, _ in picks if p is not None]
    bins = [0] * POSITION_BINS
    for p in positions:
        bins[min(int(p * POSITION_BINS), POSITION_BINS - 1)] += 1
    return {
        "started": len(picks), "ranked": len(positions), "bins": bins,
        "position": _median(positions), "age_hours": _median(age for _, age in picks),
        "trend": [
            {"position": _median(p for p, _ in group), "age_hours": _median(age for _, age in group)}
            for group in groups
        ],
    }


# ---------------------------------------------------------------- rhythm

def _peak(counts: Sequence[int]) -> Optional[int]:
    return max(range(len(counts)), key=lambda i: counts[i]) if any(counts) else None


def _quiet_run(counts: Sequence[int]) -> Optional[Dict[str, int]]:
    """The longest run of quiet hours, wrapping midnight: ``from`` inclusive, ``to`` exclusive."""
    if not any(counts):
        return None
    limit = QUIET_SHARE * sum(counts) / len(counts)
    best = (0, 0)
    for first in range(24):
        length = 0
        while length < 24 and counts[(first + length) % 24] < limit:
            length += 1
        best = max(best, (length, -first))
    length, first = best[0], -best[1]
    return {"from": first, "to": (first + length) % 24, "hours": length} if length else None


def rhythm(events: Dict[str, Stamped], win: Window) -> Dict[str, Any]:
    """Per kind of event: a weekday by hour grid (Monday first), its peaks, and the peak hour's trend."""
    kinds: Dict[str, Any] = {}
    all_hours = [0] * 24
    for kind, stamps in events.items():
        grid = [[0] * 24 for _ in range(7)]
        groups = [[win.local(m) for m in group] for group in win.split(stamps, lambda m: m)]
        for moment in (m for group in groups for m in group):
            grid[moment.weekday()][moment.hour] += 1
        hours = [sum(day[h] for day in grid) for h in range(24)]
        all_hours = [a + b for a, b in zip(all_hours, hours)]
        by_hour = [Counter(m.hour for m in group) for group in groups]
        kinds[kind] = {
            "grid": grid, "hours": hours, "total": sum(hours),
            "peak_hour": _peak(hours), "peak_day": _peak([sum(day) for day in grid]),
            "trend": [_peak([c[h] for h in range(24)]) for c in by_hour],
        }
    return {"kinds": kinds, "quiet": _quiet_run(all_hours)}


def gaps(events: Iterable[datetime], win: Window, now: datetime) -> Dict[str, Any]:
    """Stretches of :data:`MIN_GAP` or more with no event at all; the last one may still be running."""
    moments = sorted(m for m in events if win.holds(m))
    ends = moments[1:] + ([now] if moments and win.end == now else [])
    found = [(a, b) for a, b in zip(moments, ends) if b - a >= MIN_GAP]

    def hours(gap: Tuple[datetime, datetime]) -> float:
        return round((gap[1] - gap[0]).total_seconds() / 3600, 1)

    return {
        "count": len(found),
        "longest": [
            {"from": a.isoformat(), "to": b.isoformat(), "hours": hours((a, b)), "ongoing": b == now}
            for a, b in sorted(found, key=hours, reverse=True)[:GAPS_LISTED]
        ],
        "trend": [max(map(hours, group), default=None) for group in win.split(found, lambda gap: gap[0])],
    }


# -------------------------------------------------- repos at once, focus

def _segments(lanes: List[Lane], win: Window) -> Iterable[Tuple[datetime, float, int]]:
    """``(start, seconds, repos active)`` between every change, cut at the bucket edges."""
    moves: List[Tuple[datetime, int, str]] = [(edge, 0, "") for edge in win.edges]
    for lane in lanes:
        if lane.end is None:
            continue
        start, end = max(lane.start, win.start), min(lane.end, win.end)
        if start < end:
            moves += [(start, 1, lane.repo), (end, -1, lane.repo)]
    moves.sort(key=lambda move: move[0])
    active: Counter = Counter()
    for (at, step, repo), (until, _, _) in zip(moves, moves[1:] + [(win.end, 0, "")]):
        if step:
            active[repo] += step
        if until > at:
            yield at, (until - at).total_seconds(), sum(n > 0 for n in active.values())


def concurrency(lanes: List[Lane], win: Window) -> Dict[str, Any]:
    """How many repos had a running lane at the same time, weighted by time."""
    spent: List[Counter] = [Counter() for _ in win.edges]
    for at, seconds, repos in _segments(lanes, win):
        spent[win.bucket(at)][repos] += seconds

    def summary(times: Counter) -> Dict[str, Any]:
        busy = {n: s for n, s in times.items() if n}
        total = sum(busy.values())
        return {
            "average": round(sum(n * s for n, s in busy.items()) / total, 2) if total else None,
            "most": max(busy) if busy else None,
        }

    everything = sum(spent, Counter())
    levels = [0.0] * CONCURRENCY_TOP
    for repos, seconds in everything.items():
        if repos:
            levels[min(repos, CONCURRENCY_TOP) - 1] += seconds / 3600
    return {
        **summary(everything), "levels_hours": [round(h, 1) for h in levels],
        "trend": [summary(times) for times in spent],
    }


def focus(merges: List[Tuple[str, datetime]], win: Window) -> Dict[str, Any]:
    """The merged PRs' split over repos, and the share of the busiest one and two."""
    groups = [Counter(repo for repo, _ in group) for group in win.split(merges, lambda m: m[1])]

    def shares(counts: Counter) -> Dict[str, Any]:
        total = sum(counts.values())
        top = [n for _, n in counts.most_common(2)]
        return {
            "top1": round(top[0] / total, 3) if total else None,
            "top2": round(sum(top) / total, 3) if total else None,
            "repos": len(counts),
        }

    everything = sum(groups, Counter())
    return {
        **shares(everything), "total": sum(everything.values()),
        "by_repo": [{"repo": r, "merged": n} for r, n in sorted(everything.items(), key=lambda x: (-x[1], x[0]))],
        "trend": [shares(counts) for counts in groups],
    }

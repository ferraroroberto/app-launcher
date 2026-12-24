"""``GET /api/coding-flow``: the store's rows turned into the Coding page's answer.

Reads the store only, never GitHub or a lane file. Each source carries its
state; a series whose source was never read is None in every bucket, and a lane
or gate figure is None in a bucket that ended before its log began.
"""

from __future__ import annotations

from datetime import date, datetime, timezone, tzinfo
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from src.progress import buckets
from src.progress.flow import analysis, lanes, refresh, store, timeline


def _github_source(sources: Dict[str, Dict[str, Any]]) -> Dict[str, Any]:
    """The repos' reads as one state, naming those never read and those showing older rows."""
    repos = {n[len(store.GITHUB_PREFIX):]: s for n, s in sources.items() if n.startswith(store.GITHUB_PREFIX)}
    unread = sorted(n for n, s in repos.items() if s["state"] == store.UNKNOWN)
    stale = sorted(n for n, s in repos.items() if s["state"] == store.STALE)
    registry = sources.get(refresh.REGISTRY)
    reads = [s["read_at"] for s in repos.values() if s["read_at"]]
    state, reason = store.OK, None
    if not reads:
        state, reason = store.UNKNOWN, (registry or {}).get("reason") or "GitHub has not been read yet."
    elif registry and registry["reason"]:
        state, reason = store.STALE, registry["reason"]
    elif stale or unread:
        state, reason = store.STALE, "The last read failed for some repos."
    return {"state": state, "reason": reason, "read_at": min(reads) if reads else None,
            "unread_repos": unread, "stale_repos": stale}


def _file_source(sources: Dict[str, Dict[str, Any]], name: str, since: Optional[str]) -> Dict[str, Any]:
    row = sources.get(name) or {"state": store.UNKNOWN, "reason": "Not read yet.", "read_at": None}
    return {"state": row["state"], "reason": row["reason"], "read_at": row["read_at"], "since": since}


def _gates(events: List[Dict[str, Any]], win: analysis.Window) -> List[Dict[str, int]]:
    """Gate runs and red ones per bucket; only the runs labelled ``gate`` count, as the lane log does."""
    runs = [e for e in events if e["kind"] == lanes.GATE and e["label"] == lanes.GATE and e["exit"] is not None]
    return [
        {"runs": len(group), "red": sum(e["exit"] != 0 for e in group)}
        for group in win.split(runs, lambda e: store.parse(e["ts"]))
    ]


def _from(values: List[Any], since: Optional[str], win: analysis.Window) -> List[Any]:
    """``values`` with None in each bucket that ended before ``since`` (all of them when it is None)."""
    if since is None or store.parse(since) >= win.end:
        return [None] * len(values)
    first = win.bucket(max(store.parse(since), win.start))
    return [value if i >= first else None for i, value in enumerate(values)]


def _load(path: Optional[Path], now: datetime) -> Tuple[Dict[str, Any], List[timeline.Lane], List[timeline.Issue]]:
    rows = store.load(path or store.db_path())
    found = timeline.build_lanes(rows["lanes"], rows["issues"], now)
    return rows, found, timeline.build_issues(rows["issues"], found)


def read(
    *, bucket: str, first: date, last: date,
    path: Optional[Path] = None, now: Optional[datetime] = None, tz: Optional[tzinfo] = None,
) -> Dict[str, Any]:
    now = now or datetime.now(timezone.utc)
    rows, found, issues = _load(path, now)
    win = analysis.window(first, last, bucket, now, tz)
    sources = {row["name"]: row for row in rows["sources"]}
    lane_since = min((r["started_at"] for r in rows["lanes"]), default=None)
    gate_since = min((e["ts"] for e in rows["lane_events"] if e["kind"] == lanes.GATE), default=None)
    github = _github_source(sources)
    known = github["state"] != store.UNKNOWN

    merges = [(r["repo"], store.parse(r["merged_at"])) for r in rows["merges"]]
    events = {
        "merged": [at for _, at in merges],
        "started": [lane.start for lane in found],
        "filed": [issue.created for issue in issues],
    }
    counts = {kind: [len(group) for group in win.split(stamps, lambda m: m)] for kind, stamps in events.items()}
    everything = [m for stamps in events.values() for m in stamps] + [i.closed for i in issues if i.closed]
    order = analysis.queue_order(issues, win)
    parallel = analysis.concurrency(found, win)
    order["trend"] = _from(order["trend"], lane_since, win)
    parallel["trend"] = _from(parallel["trend"], lane_since, win)
    return {
        "bucket": bucket, "from": first.isoformat(), "to": last.isoformat(),
        "refreshing": refresh.in_flight(), "run": refresh.progress(),
        "sources": {
            "github": github,
            store.LANE_LOG: _file_source(sources, store.LANE_LOG, lane_since),
            store.CHIEF_MAP: _file_source(sources, store.CHIEF_MAP, None),
            store.LANE_EVENTS: _file_source(sources, store.LANE_EVENTS, gate_since),
        },
        "buckets": [b["start"] for b in buckets.bucket_plan(first, last, bucket)],
        "counts": {
            "merged": counts["merged"] if known else [None] * len(win.edges),
            "filed": counts["filed"] if known else [None] * len(win.edges),
            "started": _from(counts["started"], lane_since, win),
        },
        "pace": analysis.pace(issues, win),
        "order": order,
        "rhythm": analysis.rhythm(events, win),
        "gaps": analysis.gaps(everything, win, now),
        "concurrency": parallel,
        "focus": analysis.focus(merges, win),
        "gates": _from(_gates(rows["lane_events"], win), gate_since, win),
        "repos": sorted({issue.repo for issue in issues}),
    }


def read_issues(
    *, first: date, last: date, outcome: Optional[str], repo: Optional[str], offset: int, limit: int,
    path: Optional[Path] = None, now: Optional[datetime] = None, tz: Optional[tzinfo] = None,
) -> Dict[str, Any]:
    """One page of the issue list; ``lanes_since`` says from when a missing lane means there was none."""
    now = now or datetime.now(timezone.utc)
    rows, _, issues = _load(path, now)
    win = analysis.window(first, last, "month", now, tz)
    return {
        "lanes_since": min((r["started_at"] for r in rows["lanes"]), default=None),
        **timeline.page(issues, win.start, win.end, outcome_is=outcome, repo=repo, offset=offset, limit=limit),
    }

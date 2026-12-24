"""The work-flow maths: queue order, rhythm, gaps, repos at once and focus."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

from src.progress.flow import analysis
from src.progress.flow.timeline import Issue, Lane

UTC = timezone.utc


def at(day, hour, minute=0):
    return datetime(2026, 11, day, hour, minute, tzinfo=UTC)


NOW = at(4, 12)
WIN = analysis.window(date(2026, 11, 2), date(2026, 11, 4), "day", NOW, UTC)  # Monday to Wednesday


def issue(number, created, started=None, closed=None, repo="alpha"):
    return Issue(repo, number, "", "", created, closed, "open", None, started)


def test_queue_order_tells_oldest_first_from_newest_first():
    filed = [at(1, h) for h in range(5)]
    fifo = [issue(n, t, at(2, n), at(2, n, 30)) for n, t in enumerate(filed)]
    order = analysis.queue_order(fifo, WIN)
    assert order["position"] == 0.0 and order["bins"] == [4, 0, 0, 0, 0]
    assert (order["started"], order["ranked"]) == (5, 4)  # the last one was alone in the queue
    lifo = [issue(n, t, at(2, 9 - n), at(2, 9 - n, 30)) for n, t in enumerate(filed)]
    order = analysis.queue_order(lifo, WIN)
    assert order["position"] == 1.0 and order["bins"][-1] == 4
    assert order["trend"][1] == {"position": None, "age_hours": None}


def test_queue_order_ranks_within_the_repo():
    mixed = [issue(1, at(1, 5), at(2, 1)), issue(2, at(1, 1), repo="beta")]
    assert analysis.queue_order(mixed, WIN)["position"] is None


def test_rhythm_peaks_and_quiet_run_across_midnight():
    busy = [at(d, h) for d in (2, 3) for h in range(8, 22)] + [at(3, 9), at(3, 9, 5)]
    row = analysis.rhythm({"merged": busy}, WIN)
    merged = row["kinds"]["merged"]
    assert merged["grid"][1][9] == 3 and merged["total"] == 30
    assert (merged["peak_day"], merged["peak_hour"]) == (1, 9)
    assert merged["trend"][2] is None
    assert row["quiet"] == {"from": 22, "to": 8, "hours": 10}


def test_gaps_lists_the_longest_and_the_one_still_running():
    got = analysis.gaps([at(2, 8), at(2, 9), at(2, 14), at(4, 6)], WIN, NOW)
    assert got["count"] == 3
    assert [g["hours"] for g in got["longest"]] == [40.0, 6.0, 5.0]
    assert [g["ongoing"] for g in got["longest"]] == [False, True, False]
    assert got["trend"] == [40.0, None, 6.0]


def test_concurrency_counts_repos_not_lanes_and_cuts_at_midnight():
    lanes = [Lane("alpha", 1, at(2, 22), at(3, 2)), Lane("alpha", 2, at(2, 22), at(2, 23)),
             Lane("beta", 3, at(3, 1), at(3, 2)), Lane("beta", 4, at(3, 5), None)]
    got = analysis.concurrency(lanes, WIN)
    assert got["levels_hours"] == [3.0, 1.0, 0.0, 0.0, 0.0]
    assert (got["average"], got["most"]) == (1.25, 2)
    assert got["trend"] == [{"average": 1.0, "most": 1}, {"average": 1.5, "most": 2}, {"average": None, "most": None}]


def test_focus_shares():
    merges = [("alpha", at(2, 1))] * 6 + [("beta", at(2, 2))] * 3 + [("gamma", at(3, 1))] + [("old", at(1, 1))]
    got = analysis.focus(merges, WIN)
    assert (got["total"], got["top1"], got["top2"], got["repos"]) == (10, 0.6, 0.9, 3)
    assert got["trend"][1:] == [{"top1": 1.0, "top2": 1.0, "repos": 1}, {"top1": None, "top2": None, "repos": 0}]


def test_pace_ignores_a_lane_that_began_before_its_issue():
    row = [issue(1, at(2, 1), at(2, 3), at(2, 7)), issue(2, at(3, 5), at(3, 4), at(3, 6))]
    pace = analysis.pace(row, WIN)
    assert (pace["wait"], pace["work"], pace["total"]) == (2.0, 3.0, 3.5)
    assert pace["trend"][1]["wait"] is None


def test_week_buckets_start_at_the_range_not_before_it():
    win = analysis.window(date(2026, 11, 4), date(2026, 11, 10), "week", at(4, 0) + timedelta(days=30), UTC)
    assert win.edges == (at(4, 0), at(9, 0)) and win.end == at(11, 0)

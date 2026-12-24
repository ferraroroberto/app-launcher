"""The work-flow store: incremental reads, and a source that fails staying known as such."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import pytest

from src.clients import github, github_flow
from src.progress import totals
from src.progress.flow import refresh, report, store

UTC = timezone.utc
NOW = datetime(2026, 11, 4, 12, 0, tzinfo=UTC)
DAY = NOW.date()


def _issue(number, created, closed=None, reason=None, pr=None):
    return {"number": number, "title": f"Issue {number}", "url": f"https://example.test/issues/{number}",
            "created_at": created, "closed_at": closed, "reason": reason, "pr": pr, "merged_at": closed if pr else None}


@pytest.fixture
def box(tmp_path, monkeypatch):
    """A fake fleet of one repo, its lane files and a GitHub reader the test controls."""
    monkeypatch.setattr(totals, "resolve_repos", lambda *_: ([{"name": "alpha", "owner": "me", "repo": "alpha"}], []))

    class Box:
        chief = tmp_path / "chief-managed.json"
        log = tmp_path / "lane-log.jsonl"
        events = tmp_path / "lane-events.jsonl"
        db = tmp_path / "flow.sqlite3"
        raw = {"issues": [], "merges": [], "remaining": 4000}
        fail = False
        since: list = []

        def reader(self, _owner, _repo, since):
            self.since.append(since)
            if self.fail:
                raise github.GhError("boom")
            return self.raw

        def refresh(self, now=NOW):
            assert refresh.refresh("fleet", "projects", str(self.chief), path=self.db, now=now, reader=self.reader)

        def read(self, now=NOW):
            return report.read(bucket="day", first=DAY - timedelta(days=2), last=DAY, path=self.db, now=now, tz=UTC)

    made = Box()
    made.since = []
    return made


def test_a_store_never_filled_is_unknown_not_zero(box):
    body = box.read()
    assert {s["state"] for s in body["sources"].values()} == {"unknown"}
    assert body["counts"] == {"merged": [None] * 3, "filed": [None] * 3, "started": [None] * 3}
    assert body["gates"] == [None] * 3 and body["pace"]["wait"] is None


def test_missing_lane_files_are_unknown_while_github_still_lands(box):
    box.raw["issues"] = [_issue(1, "2026-11-04T08:00:00Z")]
    box.refresh()
    body = box.read()
    assert body["sources"]["github"]["state"] == "ok"
    assert body["sources"]["lane_log"] == {
        "state": "unknown", "reason": "lane-log.jsonl is not there", "read_at": None, "since": None}
    assert body["counts"]["filed"] == [0, 0, 1] and body["counts"]["started"] == [None] * 3


def test_second_read_starts_at_the_cursor_and_a_failure_keeps_the_rows(box):
    box.raw["issues"] = [_issue(1, "2026-11-04T08:00:00Z")]
    box.refresh()
    box.raw["issues"] = [_issue(1, "2026-11-04T08:00:00Z", "2026-11-04T11:00:00Z", "COMPLETED", 7)]
    box.refresh()
    assert box.since == [None, NOW - refresh.OVERLAP]
    box.fail = True
    box.refresh(NOW + timedelta(hours=1))
    body = box.read()
    assert body["sources"]["github"]["state"] == "stale"
    assert body["pace"]["total"] == 3.0  # one row, replaced by its newer state


def test_lane_files_are_joined_once_and_never_written(box):
    box.raw["issues"] = [_issue(1, "2026-11-04T06:00:00Z", "2026-11-04T10:00:00Z", "COMPLETED", 7),
                         _issue(2, "2026-11-04T07:00:00Z")]
    box.log.write_text("not json\n" + json.dumps(
        {"repo": "alpha", "issue": 1, "ts": "2026-11-04T10:00:00Z", "minutes": 120.0, "outcome": "merged"}) + "\n")
    box.chief.write_text(json.dumps({
        "a": {"repo": "alpha", "number": 1, "dispatched_at": "2026-11-04T07:58:00Z"},
        "b": {"repo": "alpha", "number": 2, "dispatched_at": "2026-11-04T11:00:00Z"},
        "c": {"label": "no issue"},
    }))
    gate = {"kind": "gate", "label": "gate", "checkout_key": "k"}
    box.events.write_text("".join(json.dumps(row) + "\n" for row in (
        {**gate, "exit": 1, "ts": "2026-11-04T09:00:00Z"}, {**gate, "exit": 0, "ts": "2026-11-04T09:30:00Z"},
        {**gate, "exit": 1, "label": "e2e", "ts": "2026-11-04T09:10:00Z"},
        {"kind": "steer", "sid": "s", "ts": "2026-11-04T09:00:00Z"})))
    before = [p.read_bytes() for p in (box.log, box.chief, box.events)]
    box.refresh()
    box.refresh()
    body = box.read()
    assert body["counts"]["started"] == [None, None, 2]  # issue 1's dispatch and log row are one lane
    assert body["gates"][-1] == {"runs": 2, "red": 1}
    assert body["concurrency"]["levels_hours"][0] == 3.0  # 08-10 logged, 11-12 still running
    assert [p.read_bytes() for p in (box.log, box.chief, box.events)] == before


def test_due_after_the_interval(box):
    assert refresh.due(timedelta(hours=1), path=box.db, now=NOW)
    box.refresh()
    assert not refresh.due(timedelta(hours=1), path=box.db, now=NOW + timedelta(minutes=59))
    assert refresh.due(timedelta(hours=1), path=box.db, now=NOW + timedelta(hours=1))


def test_issue_page_filters_and_counts(box):
    box.raw["issues"] = [
        _issue(1, "2026-11-03T08:00:00Z", "2026-11-04T08:00:00Z", "COMPLETED", 7),
        _issue(2, "2026-11-03T09:00:00Z", "2026-11-04T09:00:00Z", "NOT_PLANNED"),
        _issue(3, "2026-11-03T10:00:00Z", "2026-11-04T10:00:00Z", "COMPLETED"),
        _issue(4, "2026-11-04T11:00:00Z"), _issue(5, "2026-01-01T00:00:00Z"),
    ]
    box.refresh()

    def page(**kw):
        args = {"outcome": None, "repo": None, "offset": 0, "limit": 25, **kw}
        return report.read_issues(first=DAY, last=DAY, path=box.db, now=NOW, tz=UTC, **args)

    body = page()
    assert [i["number"] for i in body["issues"]] == [4, 3, 2, 1]  # 5 was not touched in the range
    assert body["counts"] == {"merged": 1, "closed": 1, "not_planned": 1, "duplicate": 0, "open": 1}
    assert [i["number"] for i in page(outcome="merged")["issues"]] == [1]
    assert [i["number"] for i in page(offset=1, limit=2)["issues"]] == [3, 2]
    assert page(repo="beta")["total"] == 0


def test_reader_takes_the_merged_closing_pr_and_stops_at_since(monkeypatch):
    calls = []

    def gh(args):
        calls.append(args)
        done = {"hasNextPage": False, "endCursor": None}
        return json.dumps({"data": {"rateLimit": {"remaining": 9}, "repository": {
            "i": {"pageInfo": done, "nodes": [{
                "number": 3, "title": "T", "url": "u", "createdAt": "a", "closedAt": "b", "stateReason": "COMPLETED",
                "closedByPullRequestsReferences": {"nodes": [
                    {"number": 8, "mergedAt": "2026-11-02"}, {"number": 9, "mergedAt": None}]}}]},
            "p": {"pageInfo": {"hasNextPage": True, "endCursor": "x"},
                  "nodes": [{"number": 8, "mergedAt": "2026-11-02", "updatedAt": "2026-10-01T00:00:00Z"}]}}}})

    monkeypatch.setattr(github, "_run_gh", gh)
    got = github_flow.repo_flow("me", "alpha", NOW)
    assert (got["issues"][0]["pr"], got["issues"][0]["merged_at"]) == (8, "2026-11-02")
    assert got["merges"] == [{"number": 8, "merged_at": "2026-11-02"}] and len(calls) == 1
    monkeypatch.setattr(github, "_run_gh", lambda _args: '{"data": {"repository": null}}')
    with pytest.raises(github.GhError, match="not readable"):
        github_flow.repo_flow("me", "alpha")


def test_an_unreadable_registry_is_a_stated_problem_not_an_empty_fleet(box, monkeypatch):
    box.refresh()

    def broken(*_):
        raise totals.TotalsError("no registry")

    monkeypatch.setattr(totals, "resolve_repos", broken)
    box.refresh()
    source = box.read()["sources"]["github"]
    assert (source["state"], source["reason"]) == (store.STALE, "no registry")

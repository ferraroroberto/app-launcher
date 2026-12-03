"""The morning digest's gate: when the Board offers the card, and what the night held."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from src.board import morning_digest
from src.board.attention_state import AttentionState


def _local(day: int, hour: int, minute: int = 0) -> datetime:
    return datetime(2026, 11, day, hour, minute).astimezone()


NOW = _local(14, 8)


def _journal(tmp_path: Path, *rows: tuple) -> Path:
    """``(when, kind, ref)`` rows as the chief writes them."""
    path = tmp_path / "chief-journal.jsonl"
    path.write_text("".join(json.dumps({
        "ts": when.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "kind": kind, "ref": ref, "text": f"{kind} {ref}",
    }) + "\n" for when, kind, ref in rows), encoding="utf-8")
    return path


def _build(journal: Path, tmp_path: Path, *, cards: tuple = (), now: datetime = NOW) -> dict:
    plan = journal.with_name("chief-plan.json")
    return morning_digest.build(plan, cards, "octo", now=now, read_path=tmp_path / "read.json")


def test_offered_from_five_with_the_entries_since_the_evening(tmp_path):
    journal = _journal(
        tmp_path,
        (_local(13, 21, 59), "merged", "demo#1"),
        (_local(13, 23), "merged", "demo#2"),
        (_local(14, 1), "failed", "demo#3"),
        (_local(14, 2), "merged", "demo#2"),
        (_local(14, 7), "merged", "demo#4"),
    )
    out = _build(journal, tmp_path)
    assert out["show"] is True and out["morning"] == "2026-11-14"
    # One per ref, newest first; 21:59 is the day before's, 07:00 still counts.
    assert [e["ref"] for e in out["journal"]["merged"]] == ["demo#4", "demo#2"]
    assert [e["ref"] for e in out["journal"]["failed"]] == ["demo#3"]
    assert out["journal"]["merged"][0]["ref_url"] == "https://github.com/octo/demo/issues/4"
    assert _build(journal, tmp_path, now=_local(14, 4, 59))["show"] is False


@pytest.mark.parametrize("rows", [
    (),
    ((_local(13, 21), "merged", "demo#1"),),
    ((_local(14, 6), "merged", "demo#1"),),
    ((_local(13, 23), "answered", ""), (_local(14, 1), "filed", "demo#2")),
])
def test_a_night_with_nothing_new_has_no_card(tmp_path, rows):
    assert _build(_journal(tmp_path, *rows), tmp_path)["show"] is False


def test_a_ci_that_went_red_overnight_is_activity_and_an_old_red_is_not(tmp_path):
    def card(since: datetime) -> dict:
        return {"kind": "ci", "state": AttentionState.FAILED,
                "age_seconds": (NOW - since) / timedelta(seconds=1)}

    quiet = tmp_path / "chief-journal.jsonl"  # no file: a known empty night
    assert _build(quiet, tmp_path, cards=(card(_local(14, 2)),))["show"] is True
    assert _build(quiet, tmp_path, cards=(card(_local(11, 2)),))["show"] is False


def test_an_unreadable_journal_is_unknown_not_an_empty_night(tmp_path):
    journal = tmp_path / "chief-journal.jsonl"
    journal.mkdir()
    out = _build(journal, tmp_path)
    assert out["show"] is True
    assert out["journal"]["state"] == "unknown" and out["journal"]["reason"]


def test_read_hides_the_card_until_the_next_morning(tmp_path):
    journal = _journal(tmp_path, (_local(13, 23), "merged", "demo#1"), (_local(14, 23), "merged", "demo#2"))
    read = tmp_path / "read.json"
    morning_digest.record_read(_local(14, 8, 30), read)
    assert _build(journal, tmp_path, now=_local(14, 18))["show"] is False
    assert _build(journal, tmp_path, now=_local(15, 8))["show"] is True
    read.write_text("{not json", encoding="utf-8")
    assert _build(journal, tmp_path)["show"] is True


def test_the_board_carries_the_digest_and_the_read_route_stamps_it(webapp_client, monkeypatch):
    from src import middleware
    monkeypatch.setattr(
        middleware.trust, "LOOPBACK_HOSTS",
        frozenset({"testclient", "127.0.0.1", "::1", "localhost"}),
    )
    client, _, _ = webapp_client
    assert client.get("/api/board").json()["digest"]["journal"]["state"] == "ok"
    assert client.post("/api/board/digest/read").json()["read_at"] == morning_digest.read_at()
    assert client.get("/api/board").json()["digest"]["show"] is False

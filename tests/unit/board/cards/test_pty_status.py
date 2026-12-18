"""A live lane with no hook state row reads its status and age from its PTY."""

from __future__ import annotations

from datetime import timedelta

import pytest

from src import board
from tests.unit.board._support import NOW, _live, _state_row


def _agy(sid: str = "agy1", *, quiet_s: float = 120, **extra):
    return _live(
        sid, "<root>/scratch", 5, agent="antigravity",
        last_output_at=(NOW - timedelta(seconds=quiet_s)).timestamp(), **extra,
    )


def _card(sess, rows=None):
    return board.merge_sessions([sess], rows or {}, now=NOW)[0]


def test_empty_agy_lane_reads_idle_with_the_age_of_its_last_output():
    card = _card(_agy(quiet_s=120))
    assert card["status"] == "idle"
    assert card["age_seconds"] == 120
    assert card["state_sid"] is None


def test_painting_agy_lane_reads_working():
    card = _card(_agy(quiet_s=2))
    assert card["status"] == "working"
    assert card["age_seconds"] == 2


def test_agy_lane_with_no_output_yet_ages_from_its_start():
    sess = _agy()
    sess["last_output_at"] = 0.0
    card = _card(sess)
    assert card["status"] == "idle"
    assert card["age_seconds"] == 300


def test_session_host_epoch_started_at_gives_a_lane_an_age():
    """The host sends ``started_at`` as an epoch float, not an ISO string."""
    sess = _live("c1", "<root>/sample", 5)
    sess["started_at"] = (NOW - timedelta(minutes=5)).timestamp()
    card = _card(sess)
    assert card["status"] == "unknown"
    assert card["age_seconds"] == 300


def test_agy_hook_row_joins_by_launcher_id_and_wins_over_the_pty():
    sess = _agy("agy1", quiet_s=2)
    row = _state_row(
        "<root>/scratch", status="idle", agent="antigravity",
        launcher_session_id="agy1", updated_min_ago=1,
    )
    card = _card(sess, {"conv-uuid": row})
    assert card["state_sid"] == "conv-uuid"
    assert card["status"] == "idle"
    assert card["age_seconds"] == 60


@pytest.mark.parametrize(
    "sess",
    [
        _live("c1", "<root>/sample", 5),
        {**_agy(), "alive": False},
        {**_agy(), "kind": "remote"},
    ],
    ids=["claude-lane", "dead-agy", "detached-agy"],
)
def test_no_pty_evidence_stays_unknown(sess):
    assert _card(sess)["status"] == "unknown"

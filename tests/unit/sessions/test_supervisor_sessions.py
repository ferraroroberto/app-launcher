"""A coding session that died without a clean end: remembered, judged, flagged
after the grace, never restarted on its own. Fake session lists, a tmp state
directory and a tmp mailbox only; no real session host or mailbox is touched."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List, Optional

import pytest

from app.webapp import supervisor
from src.clients import session as session_client
from src.supervisor import DOWN, OK, UNKNOWN, Probe, incidents, owner_stops, parts
from src.supervisor import sessions as session_parts
from src.supervisor.engine import DOWN_GRACE_SECONDS, Engine

T0 = 1_000_000.0
LATER = T0 + 60 + DOWN_GRACE_SECONDS + 1


@pytest.fixture(autouse=True)
def _isolated(monkeypatch, tmp_path):
    monkeypatch.setattr(incidents, "STATE_FILE", tmp_path / "supervisor-open.json")
    monkeypatch.setattr(owner_stops, "_stopped", {})
    monkeypatch.setattr(parts, "probe_session_host", lambda _port: Probe(OK, "answering"))


def _session(sid: str = "s1", **extra: Any) -> Dict[str, Any]:
    return {"session_id": sid, "kind": "pty", "agent": "claude", "alive": True, "label": "",
            "project_dir": "repo-a", "name": "repo-a", "manual_title": "Fix it", **extra}


class _World:
    """A sessions state file, its tombstones, an inbox and a session list."""

    def __init__(self, tmp_path: Path, monkeypatch) -> None:
        self.dir = tmp_path
        self.state = tmp_path / "sessions-state.json"
        self.inbox = tmp_path / "inbox"
        self.inbox.mkdir()
        self.live: Optional[List[Dict[str, Any]]] = []
        self.rows: Dict[str, Any] = {}
        self.cfg = SimpleNamespace(
            session_host_port=1, chief_inbox_dir=str(self.inbox),
            sessions_state_file=str(self.state),
        )
        self.engine, self.watch = Engine(), session_parts.SessionWatch()
        monkeypatch.setattr(session_client, "list_sessions", self._list)
        self.write_rows()

    def _list(self, _port: int) -> List[Dict[str, Any]]:
        if self.live is None:
            raise ConnectionError("refused")
        return self.live

    def write_rows(self) -> None:
        self.state.write_text(json.dumps(self.rows), encoding="utf-8")

    def run(self, now: float):
        return supervisor.tick_once(
            self.cfg, self.engine, None, self.inbox, now=now, watch=self.watch)

    def run_alive(self, now: float = T0) -> None:
        """One tick that sees ``s1`` running, its row claiming conversation ``conv-1``."""
        self.live = [_session()]
        self.rows = {"conv-1": {"status": "working", "launcher_session_id": "s1",
                                "cwd": "repo-a", "name": "repo-a"}}
        self.write_rows()
        self.run(now)

    def events(self) -> List[Dict[str, Any]]:
        return [json.loads(p.read_text(encoding="utf-8")) for p in self.inbox.glob("*.json")]


@pytest.fixture
def world(tmp_path, monkeypatch) -> _World:
    w = _World(tmp_path, monkeypatch)
    monkeypatch.setattr(
        session_parts, "state_sid_for_session",
        lambda live, rows, sid: "conv-1" if sid == "s1" and rows else None,
    )
    return w


def _session_statuses(statuses):
    return [s for s in statuses if s.id.startswith(session_parts.PART_PREFIX)]


def _session_cards(statuses):
    cards = supervisor.board_cards(supervisor.Snapshot(read=True, statuses=statuses))
    return [c for c in cards if c["part"].startswith(session_parts.PART_PREFIX)]


def test_a_session_that_died_without_a_clean_end_is_flagged_after_the_grace(world):
    world.run_alive()
    world.live = []
    statuses, _ = world.run(T0 + 60)
    (down,) = _session_statuses(statuses)
    assert down.state == DOWN and down.flag is None
    statuses, changes = world.run(LATER)
    (down,) = _session_statuses(statuses)
    assert down.flag and down.restart_session == "s1"
    assert "restart" not in [c.kind for c in changes]
    assert [(e["kind"], e["part"]) for e in world.events()] == [("part-down", "session:s1")]
    world.run(LATER + 60)
    assert len(world.events()) == 1


def test_the_flagged_row_carries_a_restart_for_that_session(world):
    world.run_alive()
    world.live = []
    world.run(T0 + 60)
    statuses, _ = world.run(LATER)
    (card,) = _session_cards(statuses)
    assert card["state"] == "failed" and card["recover"] == ""
    assert card["restart"] == {"session_id": "s1", "name": "repo-a"}


def test_a_session_still_inside_its_grace_has_no_restart_yet(world):
    world.run_alive()
    world.live = []
    statuses, _ = world.run(T0 + 60)
    (card,) = _session_cards(statuses)
    assert "restart" not in card and card["part_state"] == "down"


@pytest.mark.parametrize("how", ["tombstone", "session-end mark", "stopped mark", "launcher stop"])
def test_a_session_that_ended_on_purpose_is_never_flagged(world, how):
    world.run_alive()
    if how == "tombstone":
        (world.dir / "sessions-ended.json").write_text(
            json.dumps({"conv-1": "2026-12-07T10:00:00Z"}), encoding="utf-8")
    elif how == "session-end mark":
        (world.inbox / ".session-end-s1.stamp").write_text("", encoding="utf-8")
    elif how == "stopped mark":
        (world.inbox / ".stopped-s1.stamp").write_text("", encoding="utf-8")
    else:
        owner_stops.note("s1", now=T0)
    world.live = []
    for now in (T0 + 60, LATER, LATER + 60):
        statuses, _ = world.run(now)
        assert _session_statuses(statuses) == []
    assert world.events() == [] and world.watch.gone == {}


def test_the_ended_stamp_on_a_state_row_is_not_a_clean_end(world):
    world.run_alive()
    world.live = []
    world.rows = {"conv-1": {"status": "ended", "launcher_session_id": "s1"}}
    world.write_rows()
    statuses, _ = world.run(T0 + 60)
    assert [s.state for s in _session_statuses(statuses)] == [DOWN]


def test_an_unreadable_session_list_is_unknown_and_never_flags(world):
    world.run_alive()
    world.live = None
    for now in (T0 + 60, LATER):
        statuses, _ = world.run(now)
    # Nothing was seen leaving, so there is nothing to judge: no part, no flag.
    assert _session_statuses(statuses) == [] and world.events() == []


def test_a_death_seen_while_the_list_was_unreadable_is_unknown_not_ok(world):
    world.run_alive()
    world.live = []
    world.run(T0 + 60)
    world.live = None
    statuses, _ = world.run(LATER)
    (status,) = _session_statuses(statuses)
    assert status.state == UNKNOWN and status.flag is None and world.events() == []


def test_an_unreadable_tombstone_file_is_unknown(world):
    world.run_alive()
    (world.dir / "sessions-ended.json").write_text("{not json", encoding="utf-8")
    world.live = []
    statuses, _ = world.run(T0 + 60)
    assert [s.state for s in _session_statuses(statuses)] == [UNKNOWN]


def test_a_flagged_session_closes_when_its_conversation_runs_again(world, monkeypatch):
    world.run_alive()
    world.live = []
    world.run(T0 + 60)
    world.run(LATER)
    assert "session:s1" in incidents.read_open()
    world.live = [_session("s2")]
    world.rows = {"conv-1": {"status": "working", "launcher_session_id": "s2"}}
    world.write_rows()
    monkeypatch.setattr(session_parts, "state_sid_for_session", lambda live, rows, sid: "conv-1")
    statuses, _ = world.run(LATER + 60)
    assert _session_statuses(statuses) == []
    assert incidents.read_open() == {}


def test_a_restart_that_forgets_the_session_closes_its_incident(world):
    world.run_alive()
    world.live = []
    world.run(T0 + 60)
    world.run(LATER)
    world.watch.forget("s1")
    statuses, _ = world.run(LATER + 60)
    assert _session_statuses(statuses) == [] and incidents.read_open() == {}


def test_a_death_is_forgotten_after_a_day(world):
    world.run_alive()
    world.live = []
    world.run(T0 + 60)
    world.run(T0 + 60 + session_parts.FORGET_AFTER_SECONDS + 1)
    assert world.watch.gone == {}


@pytest.mark.parametrize("extra", [
    {"label": "chief"}, {"label": "telegram:bot"}, {"agent": "codex"}, {"kind": "remote"},
])
def test_only_a_session_the_restart_route_takes_is_remembered(world, extra):
    world.live = [_session(**extra)]
    world.rows = {"conv-1": {"status": "working"}}
    world.write_rows()
    world.run(T0)
    assert world.watch.alive == {}


def test_a_session_without_a_conversation_id_is_not_remembered(world, monkeypatch):
    monkeypatch.setattr(session_parts, "state_sid_for_session", lambda *_a: None)
    world.live = [_session()]
    world.run(T0)
    assert world.watch.alive == {}


def test_a_session_the_host_lists_as_not_alive_counts_as_gone(world):
    world.run_alive()
    world.live = [_session(alive=False)]
    statuses, _ = world.run(T0 + 60)
    assert [s.state for s in _session_statuses(statuses)] == [DOWN]


def test_every_stop_the_launcher_asks_for_is_recorded(monkeypatch):
    class _Resp:
        status_code = 200

        def json(self):
            return {}

    monkeypatch.setattr(session_client._loopback_http.SESSION, "request", lambda *a, **k: _Resp())
    session_client.stop(8446, "s7", "kill")
    assert owner_stops.was_stopped("s7") and not owner_stops.was_stopped("s8")

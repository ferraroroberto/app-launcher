"""Each moving part of a session: probed, restarted once, then flagged; the
session host only ever flagged. Fake probes, a fake HTTP pool and a tmp
mailbox only; no real process, session host or mailbox is touched."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
import requests

from app.webapp import supervisor
from src.supervisor import DOWN, OK, UNKNOWN, Probe, incidents, parts
from src.supervisor.engine import DOWN_GRACE_SECONDS, Engine, Part


@pytest.fixture(autouse=True)
def _isolated_incidents(monkeypatch, tmp_path):
    """Never the live open-incidents file."""
    monkeypatch.setattr(incidents, "STATE_FILE", tmp_path / "supervisor-open.json")


T0 = 1_000_000.0
LATER = T0 + DOWN_GRACE_SECONDS + 1


def _part(restart=None) -> Part:
    return Part(id="p", label="Part", probe=lambda: Probe(DOWN, "gone"), restart=restart)


class TestEngine:
    def test_down_restarts_once_after_grace_then_flags(self):
        calls = []
        part, eng = _part(lambda: calls.append(1) or True), Engine()
        eng.step(part, Probe(DOWN, "gone"), T0)
        assert calls == [] and eng.flag("p") is None
        kinds = [c.kind for c in eng.step(part, Probe(DOWN, "gone"), LATER)]
        assert kinds == ["restart"] and calls == [1] and eng.flag("p") is None
        kinds = [c.kind for c in eng.step(part, Probe(DOWN, "gone"), LATER + DOWN_GRACE_SECONDS + 1)]
        assert kinds == ["flag"] and calls == [1]
        assert eng.flag("p").endswith("one automatic restart did not bring it back")
        eng.step(part, Probe(DOWN, "gone"), LATER * 2)
        assert calls == [1]

    def test_ok_clears_the_incident_so_a_new_fault_gets_its_restart(self):
        calls = []
        part, eng = _part(lambda: calls.append(1) or True), Engine()
        for t in (T0, LATER, LATER + DOWN_GRACE_SECONDS + 1):
            eng.step(part, Probe(DOWN, "gone"), t)
        eng.step(part, Probe(OK, "fine"), T0 + 1000)
        assert eng.flag("p") is None
        eng.step(part, Probe(DOWN, "gone"), T0 + 2000)
        eng.step(part, Probe(DOWN, "gone"), T0 + 2000 + DOWN_GRACE_SECONDS + 1)
        assert calls == [1, 1]

    def test_unknown_never_advances_or_clears(self):
        eng, part = Engine(), _part()
        eng.step(part, Probe(UNKNOWN, "?"), T0)
        eng.step(part, Probe(UNKNOWN, "?"), LATER)
        assert eng.flag("p") is None
        eng.step(part, Probe(DOWN, "gone"), T0)
        eng.step(part, Probe(DOWN, "gone"), LATER)
        eng.step(part, Probe(UNKNOWN, "?"), LATER + 10)
        assert eng.flag("p") == "gone"

    def test_a_flag_only_part_is_flagged_without_a_restart(self):
        eng, part = Engine(), _part()
        eng.step(part, Probe(DOWN, "gone"), T0)
        assert [c.kind for c in eng.step(part, Probe(DOWN, "gone"), LATER)] == ["flag"]

    def test_a_refused_restart_flags_at_once(self):
        eng, part = Engine(), _part(lambda: False)
        eng.step(part, Probe(DOWN, "gone"), T0)
        assert [c.kind for c in eng.step(part, Probe(DOWN, "gone"), LATER)] == ["restart", "flag"]
        assert eng.flag("p").endswith("restart was refused")


class _Resp:
    def __init__(self, status: int):
        self.status_code = status


@pytest.mark.parametrize("outcome, state", [
    (_Resp(200), OK),
    (_Resp(503), DOWN),
    (requests.ConnectionError("refused"), DOWN),
    (requests.ConnectTimeout("slow"), UNKNOWN),
    (requests.ReadTimeout("slow"), UNKNOWN),
])
def test_session_host_probe_states(monkeypatch, outcome, state):
    def fake(*_a, **_k):
        if isinstance(outcome, Exception):
            raise outcome
        return outcome
    monkeypatch.setattr(parts._loopback_http, "pooled_request", fake)
    assert parts.probe_session_host(1).state == state


def _cfg(tmp_path):
    return SimpleNamespace(session_host_port=1, chief_inbox_dir=str(tmp_path / "inbox"))


def _down(monkeypatch):
    monkeypatch.setattr(parts, "probe_session_host", lambda _port: Probe(DOWN, "not reachable"))


def test_the_session_host_is_flagged_with_its_command_and_never_restarted(monkeypatch, tmp_path):
    _down(monkeypatch)
    eng, inbox = Engine(), tmp_path / "inbox"
    supervisor.tick_once(_cfg(tmp_path), eng, None, inbox, now=T0)
    statuses, changes = supervisor.tick_once(_cfg(tmp_path), eng, None, inbox, now=LATER)
    assert "restart" not in [c.kind for c in changes]
    host = statuses[0]
    assert host.flag == "not reachable" and host.recover == parts.SESSION_HOST_RECOVER
    events = [json.loads(p.read_text(encoding="utf-8")) for p in inbox.glob("*.json")]
    assert [(e["kind"], e["part"]) for e in events] == [("part-down", "session-host")]
    # Still flagged next tick: the open incident publishes nothing new.
    supervisor.tick_once(_cfg(tmp_path), eng, None, inbox, now=LATER + 60)
    assert len(list(inbox.glob("*.json"))) == 1
    cards = supervisor.board_cards(supervisor.Snapshot(read=True, statuses=statuses))
    assert cards[0]["state"] == "failed" and cards[0]["recover"] == parts.SESSION_HOST_RECOVER


def test_ok_closes_the_incident(monkeypatch, tmp_path):
    _down(monkeypatch)
    eng, inbox = Engine(), tmp_path / "inbox"
    for t in (T0, LATER):
        supervisor.tick_once(_cfg(tmp_path), eng, None, inbox, now=t)
    assert "session-host" in incidents.read_open()
    monkeypatch.setattr(parts, "probe_session_host", lambda _port: Probe(OK, "answering"))
    statuses, _ = supervisor.tick_once(_cfg(tmp_path), eng, None, inbox, now=LATER + 60)
    assert incidents.read_open() == {}
    assert supervisor.board_cards(supervisor.Snapshot(read=True, statuses=statuses)) == []


def test_a_flagged_channel_bot_publishes_and_closes_when_the_heal_loop_drops_it(monkeypatch, tmp_path):
    monkeypatch.setattr(parts, "probe_session_host", lambda _port: Probe(OK, "answering"))
    heal = SimpleNamespace(degraded_since={}, restarted_at={"bot": T0}, flagged={"bot": "no server; one automatic restart did not bring it back"})
    inbox = tmp_path / "inbox"
    statuses, _ = supervisor.tick_once(_cfg(tmp_path), Engine(), heal, inbox, now=T0)
    cards = supervisor.board_cards(supervisor.Snapshot(read=True, statuses=statuses))
    assert [(c["part"], c["part_state"]) for c in cards] == [("channel-plugin:bot", "flagged")]
    assert "channel-plugin:bot" in incidents.read_open()
    supervisor.tick_once(_cfg(tmp_path), Engine(), SimpleNamespace(degraded_since={}, restarted_at={}, flagged={}), inbox, now=T0 + 60)
    assert incidents.read_open() == {}


def test_an_unread_heal_loop_keeps_a_channel_incident_open(monkeypatch, tmp_path):
    monkeypatch.setattr(parts, "probe_session_host", lambda _port: Probe(OK, "answering"))
    heal = SimpleNamespace(degraded_since={}, restarted_at={}, flagged={"bot": "no server"})
    supervisor.tick_once(_cfg(tmp_path), Engine(), heal, tmp_path / "inbox", now=T0)
    supervisor.tick_once(_cfg(tmp_path), Engine(), None, tmp_path / "inbox", now=T0 + 60)
    assert "channel-plugin:bot" in incidents.read_open()


def test_an_unread_supervisor_is_unknown_on_the_board():
    assert supervisor.section(None) == {"available": False, "parts": []}
    assert supervisor.board_cards(supervisor.Snapshot()) == []

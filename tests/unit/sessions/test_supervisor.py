"""Each moving part of a session: probed, restarted once, then flagged; the
session host only ever flagged. Fake probes, a fake HTTP pool and a tmp
mailbox only; no real process, session host or mailbox is touched."""

from __future__ import annotations

import json
import os
import time
from datetime import datetime, timezone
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


NOW = time.time()
BUSY, IDLE = "⠋ Build", "✳ Build"


def _iso(epoch: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(epoch))


def _write_state(path, age_s: float, now: float, status: str = "working", row_age_s=None):
    """One row for the session ``_live`` builds; the file and the row are ``age_s`` old."""
    stamp = now - (age_s if row_age_s is None else row_age_s)
    row = {"status": status, "updated_at": _iso(stamp), "launcher_session_id": "a", "agent": "claude"}
    path.write_text(json.dumps({"s1": row}), encoding="utf-8")
    os.utime(path, (now - age_s, now - age_s))
    return path


def _live(title: str, now: float, **extra):
    return {
        "session_id": "a", "alive": True, "agent": "claude",
        "live_title": title, "last_output_at": now - 5, **extra,
    }


class TestHookRelayProbe:
    def test_an_unreadable_state_file_is_down(self, tmp_path):
        probe = parts.probe_hook_relay(str(tmp_path / "missing.json"), lambda: [], now=NOW)
        assert probe.state == DOWN and "fleet-config" in probe.reason

    @pytest.mark.parametrize("minutes", [11, 15, 20, 90])
    def test_a_session_printing_inside_one_long_turn_is_never_down(self, tmp_path, minutes):
        # The hooks write at turn boundaries only: a long build prints the whole
        # time and leaves the file alone, and that is a healthy relay.
        path = _write_state(tmp_path / "s.json", minutes * 60, NOW)
        probe = parts.probe_hook_relay(str(path), lambda: [_live(BUSY, NOW)], now=NOW)
        assert probe.state == OK

    def test_a_turn_that_ended_without_the_file_recording_it_is_down(self, tmp_path):
        path = _write_state(tmp_path / "s.json", 601, NOW)
        probe = parts.probe_hook_relay(str(path), lambda: [_live(IDLE, NOW)], now=NOW)
        assert probe.state == DOWN and "10 min" in probe.reason

    def test_an_ended_turn_inside_the_window_is_not_yet_down(self, tmp_path):
        path = _write_state(tmp_path / "s.json", 120, NOW)
        assert parts.probe_hook_relay(str(path), lambda: [_live(IDLE, NOW)], now=NOW).state == UNKNOWN

    def test_one_interrupted_session_is_not_down_while_the_file_keeps_changing(self, tmp_path):
        path = _write_state(tmp_path / "s.json", 60, NOW, row_age_s=5000)
        assert parts.probe_hook_relay(str(path), lambda: [_live(IDLE, NOW)], now=NOW).state == OK

    def test_a_recorded_stop_agrees_with_an_idle_title(self, tmp_path):
        path = _write_state(tmp_path / "s.json", 5000, NOW, status="needs-you")
        assert parts.probe_hook_relay(str(path), lambda: [_live(IDLE, NOW)], now=NOW).state == OK

    @pytest.mark.parametrize("sessions", [
        [],
        [{"session_id": "a", "alive": True, "agent": "claude"}],
        [dict(_live(IDLE, NOW, alive=False))],
        [dict(_live(IDLE, NOW, agent="pi"))],
        [dict(_live(IDLE, NOW, session_id="other"))],
    ])
    def test_no_evidence_is_unknown_even_with_a_stale_file(self, tmp_path, sessions):
        path = _write_state(tmp_path / "s.json", 5000, NOW)
        assert parts.probe_hook_relay(str(path), lambda: sessions, now=NOW).state == UNKNOWN

    def test_an_unreadable_session_list_is_unknown(self, tmp_path):
        path = _write_state(tmp_path / "s.json", 5000, NOW)

        def boom():
            raise requests.ConnectionError("refused")
        assert parts.probe_hook_relay(str(path), boom, now=NOW).state == UNKNOWN


def _tick_relay(monkeypatch, tmp_path, title: str, age_s: float):
    state = _write_state(tmp_path / "s.json", age_s, time.time())
    monkeypatch.setattr(parts, "probe_session_host", lambda _port: Probe(OK, "answering"))
    monkeypatch.setattr(
        supervisor.session_client, "list_sessions", lambda _port: [_live(title, time.time())],
    )
    cfg = SimpleNamespace(
        session_host_port=1, chief_inbox_dir=str(tmp_path / "inbox"), sessions_state_file=str(state),
    )
    eng, inbox = Engine(), tmp_path / "inbox"
    supervisor.tick_once(cfg, eng, None, inbox, now=T0)
    statuses, changes = supervisor.tick_once(cfg, eng, None, inbox, now=LATER)
    return statuses, changes, inbox


def test_a_stuck_hook_relay_is_flagged_without_a_command_or_restart(monkeypatch, tmp_path):
    statuses, changes, inbox = _tick_relay(monkeypatch, tmp_path, IDLE, 5000)
    assert "restart" not in [c.kind for c in changes]
    relay = next(s for s in statuses if s.id == parts.HOOK_RELAY_ID)
    assert relay.state == DOWN and relay.flag and relay.recover == ""
    cards = supervisor.board_cards(supervisor.Snapshot(read=True, statuses=statuses))
    assert [(c["part"], c["part_state"]) for c in cards] == [("hook-relay", "flagged")]
    events = [json.loads(p.read_text(encoding="utf-8")) for p in inbox.glob("*.json")]
    assert [(e["kind"], e["part"]) for e in events] == [("part-down", "hook-relay")]


def test_sessions_mid_turn_send_no_part_down_event(monkeypatch, tmp_path):
    statuses, _, inbox = _tick_relay(monkeypatch, tmp_path, BUSY, 20 * 60)
    relay = next(s for s in statuses if s.id == parts.HOOK_RELAY_ID)
    assert relay.state == OK and not relay.flag
    assert not list(inbox.glob("*.json"))


def _transcript(tmp_path, at: float):
    """A transcript whose newest conversation line is stamped ``at``."""
    path = tmp_path / "t.jsonl"
    path.write_text(json.dumps({
        "type": "assistant", "message": {"role": "assistant"}, "timestamp": _iso(at),
    }) + "\n", encoding="utf-8")
    return str(path)


def _row_with_transcript(path, transcript: str, age_s: float):
    data = json.loads(path.read_text(encoding="utf-8"))
    data["s1"]["transcript_path"] = transcript
    path.write_text(json.dumps(data), encoding="utf-8")
    os.utime(path, (NOW - age_s, NOW - age_s))


def test_a_flagged_hook_relay_names_the_session_it_counted(monkeypatch, tmp_path):
    statuses, _, inbox = _tick_relay(monkeypatch, tmp_path, IDLE, 5000)
    relay = next(s for s in statuses if s.id == parts.HOOK_RELAY_ID)
    assert relay.sessions[0]["session_id"] == "a" and relay.sessions[0]["agent"] == "claude"
    [event] = [json.loads(p.read_text(encoding="utf-8")) for p in inbox.glob("*.json")]
    assert event["sessions"] == [dict(relay.sessions[0])]
    assert event["launcher_sid"] == "a" and event["agent"] == "claude"
    assert "(claude)" in event["reason"]


def test_several_counted_sessions_are_all_named_and_none_fills_the_envelope(tmp_path):
    rows = {
        f"s{i}": {"status": "working", "updated_at": _iso(NOW - 5000),
                  "launcher_session_id": sid, "agent": "claude"}
        for i, sid in enumerate(("a", "b"))
    }
    path = tmp_path / "s.json"
    path.write_text(json.dumps(rows), encoding="utf-8")
    os.utime(path, (NOW - 5000, NOW - 5000))
    live = [
        _live(IDLE, NOW, session_id=sid, name=f"lane {sid}", project_dir=f"C:/x/repo-{sid}")
        for sid in ("a", "b")
    ]
    probe = parts.probe_hook_relay(str(path), lambda: live, now=NOW)
    assert [(s["session_id"], s["repo"], s["label"]) for s in probe.sessions] == [
        ("a", "repo-a", "lane a"), ("b", "repo-b", "lane b"),
    ]
    assert "lane a (claude), lane b (claude)" in probe.reason
    event = incidents.build_event(
        supervisor.PartStatus("hook-relay", "x", DOWN, probe.reason, probe.reason, sessions=probe.sessions),
        "t", datetime.now(timezone.utc),
    )
    assert event["launcher_sid"] is None and len(event["sessions"]) == 2


def test_a_session_with_no_turn_since_its_row_was_written_is_not_counted(tmp_path):
    # Idle title, row still "working", file quiet: but the transcript holds
    # nothing after the row, so no turn ended that the hooks could have missed.
    path = _write_state(tmp_path / "s.json", 5000, NOW)
    _row_with_transcript(path, _transcript(tmp_path, NOW - 6000), 5000)
    probe = parts.probe_hook_relay(str(path), lambda: [_live(IDLE, NOW)], now=NOW)
    assert probe.state == UNKNOWN and probe.sessions == ()


def test_a_session_that_replied_after_its_row_was_written_is_counted(tmp_path):
    path = _write_state(tmp_path / "s.json", 5000, NOW)
    _row_with_transcript(path, _transcript(tmp_path, NOW - 4000), 5000)
    probe = parts.probe_hook_relay(str(path), lambda: [_live(IDLE, NOW)], now=NOW)
    assert probe.state == DOWN and [s["session_id"] for s in probe.sessions] == ["a"]


def test_a_session_with_no_turn_raises_no_part_down_event(monkeypatch, tmp_path):
    state = _write_state(tmp_path / "s.json", 5000, time.time())
    _row_with_transcript(state, _transcript(tmp_path, time.time() - 6000), 5000)
    monkeypatch.setattr(parts, "probe_session_host", lambda _port: Probe(OK, "answering"))
    monkeypatch.setattr(
        supervisor.session_client, "list_sessions", lambda _port: [_live(IDLE, time.time())],
    )
    cfg = SimpleNamespace(
        session_host_port=1, chief_inbox_dir=str(tmp_path / "inbox"), sessions_state_file=str(state),
    )
    eng, inbox = Engine(), tmp_path / "inbox"
    supervisor.tick_once(cfg, eng, None, inbox, now=T0)
    statuses, _ = supervisor.tick_once(cfg, eng, None, inbox, now=LATER)
    assert next(s for s in statuses if s.id == parts.HOOK_RELAY_ID).flag is None
    assert not list(inbox.glob("*.json"))

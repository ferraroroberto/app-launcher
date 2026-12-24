"""The lane wake trail: what the evidence says about a lane, and ``unknown`` where it cannot be read."""

from __future__ import annotations

import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional

import pytest

from app.webapp import observability
from src.chief import fleet_constants
from src.chief.lanes import wake_trail
from src.monitoring import log_window

NOW = datetime(2026, 3, 4, 12, 0, 0)
SID = "a1b2c3d4e5f6"


def _iso(at: datetime) -> str:
    return at.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


class Pc:
    """The chief's state folder, the webapp's log and the Claude transcripts, minute by minute."""

    def __init__(self, root: Path) -> None:
        self.inbox = root / "chief-inbox"
        self.registry = root / "chief-managed.json"
        self.state = root / "sessions-state.json"
        self.doorbell = root / wake_trail.DOORBELL_LOG_NAME
        self.transcripts = root / "transcripts"
        self.rows: dict = {}
        self.debounce: Optional[int] = 45
        self.inbox.mkdir()
        self.transcripts.mkdir()
        self.state.write_text("{}", encoding="utf-8")
        self.doorbell.write_text("", encoding="utf-8")

    def ago(self, minutes: float) -> datetime:
        return NOW - timedelta(minutes=minutes)

    def lane(self, dispatched: float, *ends: float, sid: str = SID, number: int = 12, agent: str = "claude") -> None:
        """A dispatched lane whose conversation holds a turn end at each of ``ends``."""
        self.rows[sid] = {"repo": "demo", "number": number, "agent": agent, "dispatched_at": _iso(self.ago(dispatched))}
        self.registry.write_text(json.dumps(self.rows), encoding="utf-8")
        opened = self.ago(dispatched) + timedelta(seconds=5)
        lines: list = [{"type": "user", "timestamp": _iso(opened), "message": {"content": f"/issue-start {number} now"}}]
        lines += [{"type": "system", "subtype": "stop_hook_summary", "timestamp": _iso(self.ago(m))} for m in ends]
        path = self.transcripts / f"{sid}.jsonl"
        path.write_text("".join(json.dumps(line) + "\n" for line in lines), encoding="utf-8")
        os.utime(path, (NOW.timestamp(), NOW.timestamp()))

    def mark(self, minutes: float, name: str = f".turn-end-{SID}") -> None:
        path = self.inbox / name
        path.write_text("", encoding="utf-8")
        at = self.ago(minutes).timestamp()
        os.utime(path, (at, at))

    def log(self, minutes: float, text: str) -> None:
        with open(self.doorbell, "a", encoding="utf-8") as handle:
            handle.write(f"{self.ago(minutes):%Y-%m-%d %H:%M:%S},000 [INFO] {text}\n")

    def handled(self, minutes: float) -> None:
        """The webapp's lines for an event the chief was rung for and took."""
        self.log(minutes, "🤖 chief autopilot (on, 1 new worker event(s)): AUTOPILOT=done closed=0 left=1 unknown=0")
        self.log(minutes - 0.1, "🔔 chief doorbell rang, chief started a turn after=1s (idle=True pending=1) reason=x")
        self.log(minutes - 0.2, "🔕 chief doorbell skip: mailbox empty (idle=None pending=0)")

    def event(self, minutes: float, folder: str = "") -> None:
        (self.inbox / folder).mkdir(exist_ok=True)
        (self.inbox / folder / "1-e.json").write_text(json.dumps(
            {"kind": "turn-end", "launcher_sid": SID, "ts": _iso(self.ago(minutes))}), encoding="utf-8")

    def trail(self, minutes: int = 180) -> dict:
        return wake_trail.build(wake_trail.Sources(
            self.inbox, self.registry, self.state, self.registry.parent / "projects", self.doorbell,
            self.debounce), minutes, now=NOW)

    def only(self, minutes: int = 180) -> dict:
        lanes = self.trail(minutes)["lanes"]
        assert len(lanes) == 1, lanes
        return lanes[0]


@pytest.fixture
def pc(tmp_path: Path, monkeypatch) -> Pc:
    made = Pc(tmp_path)
    monkeypatch.setattr(wake_trail, "claude_project_folders_all_spellings", lambda folder: [made.transcripts])
    return made


def _verdicts(lane: dict) -> list:
    return [turn["verdict"] for turn in lane["turns"]]


def test_the_log_name_is_the_one_the_webapp_writes() -> None:
    assert observability._DOORBELL_LOG_PATH == log_window.LOG_DIR / wake_trail.DOORBELL_LOG_NAME


def test_the_drop_rule_is_read_from_the_hook_itself(tmp_path: Path) -> None:
    assert fleet_constants.turn_end_debounce_seconds(str(tmp_path)) is None
    (tmp_path / "hooks").mkdir()
    (tmp_path / "hooks" / "chief_inbox.py").write_text("TURN_END_DEBOUNCE_SECONDS = 45\n", encoding="utf-8")
    assert fleet_constants.turn_end_debounce_seconds(str(tmp_path)) == 45


def test_a_published_turn_end_shows_its_ring_its_chief_turn_and_the_wait(pc: Pc) -> None:
    pc.lane(100, 61)
    pc.mark(61.01)
    pc.handled(60)
    lane = pc.only()
    assert (lane["lane"], lane["cause"], lane["why"]) == ("demo#12", "B", "published and handled, then quiet 1h 1m")
    assert lane["idle_s"] == 61 * 60
    assert (lane["turns"][0]["ring"], lane["turns"][0]["chief"]) == ("rang", "handled")


def test_a_turn_end_the_hook_dropped_is_named_when_the_lane_then_sat_quiet(pc: Pc) -> None:
    pc.lane(100, 61, 60.5)
    pc.mark(61)
    pc.handled(60)
    lane = pc.only()
    assert (lane["cause"], lane["why"]) == ("A", "turn end debounced, not published, quiet 1h 0m")
    assert [(t["verdict"], t["since_s"]) for t in lane["turns"]] == [("debounced", 30), ("published", None)]


@pytest.mark.parametrize("stamped", [None, 90])
def test_a_turn_end_no_stamp_covers_was_not_published(pc: Pc, stamped: Optional[float]) -> None:
    pc.lane(100, *([stamped] if stamped else []), 30)
    if stamped:
        pc.mark(stamped)
    lane = pc.only()
    assert (lane["cause"], lane["why"]) == ("A", "turn end not published, quiet 30m")


def test_a_quick_duplicate_does_not_blame_the_hook_for_a_later_hold(pc: Pc) -> None:
    pc.lane(100, 62, 61.8, 60.5)
    pc.mark(60.5)
    pc.handled(60)
    lane = pc.only()
    assert lane["cause"] == "B" and lane["earlier"] == 1
    assert _verdicts(lane) == ["published", "debounced"]


def test_an_earlier_turn_end_whose_stamp_is_gone_is_never_called_published(pc: Pc) -> None:
    pc.lane(100, 90, 30)
    pc.mark(30)
    assert _verdicts(pc.only()) == ["published", "stamp overwritten"]


def test_a_turn_end_dropped_a_moment_ago_is_not_yet_a_verdict(pc: Pc) -> None:
    pc.lane(100, 1, 0.5)
    pc.mark(1)
    assert pc.only()["cause"] == "unknown"


def test_the_autopilot_closing_it_needs_no_ring_and_a_later_ring_is_not_its_own(pc: Pc) -> None:
    pc.lane(100, 60)
    pc.mark(60)
    pc.log(59, "🤖 chief autopilot (on, 1 new worker event(s)): AUTOPILOT=done closed=1 left=0 unknown=0")
    pc.log(50, "🔔 chief doorbell rang, submit confirmed after=0s (pending=1) reason=None")
    lane = pc.only()
    assert (lane["cause"], lane["turns"][0]["ring"], lane["turns"][0]["chief"]) == ("B", None, "autopilot")


@pytest.mark.parametrize("folder, chief, why", [
    ("", "none", "has not taken it"), (".claimed", "claimed", "has not finished"),
])
def test_an_event_still_in_the_mailbox_is_not_handled(pc: Pc, folder: str, chief: str, why: str) -> None:
    pc.lane(100, 60)
    pc.mark(60)
    pc.event(60, folder)
    pc.log(59, "⚠️ chief doorbell ring failed: SessionHostError status=403 (pending=1) why=[the host refused the call]")
    lane = pc.only()
    assert lane["cause"] == "unknown" and why in lane["why"]
    turn = lane["turns"][0]
    assert (turn["chief"], turn["ring"], turn["ring_why"]) == (chief, "failed", "the host refused the call")


def test_a_stamp_the_webapp_never_saw_an_event_for_is_not_handled(pc: Pc) -> None:
    pc.lane(100, 60)
    pc.mark(60)
    lane = pc.only()
    assert (lane["cause"], lane["turns"][0]["chief"]) == ("unknown", "unknown")


def test_an_ended_lane_shows_its_end_and_no_idle_time(pc: Pc) -> None:
    pc.lane(100, 30, 19)
    pc.mark(30)
    pc.handled(29)
    pc.mark(20, f".session-end-{SID}.stamp")
    pc.mark(19.9, f".stopped-{SID}.stamp")
    lane = pc.only()
    assert (lane["ended"], lane["idle_s"], lane["why"]) == (
        "the chief stopped the lane", None, "published and handled, then quiet 10m")
    assert _verdicts(lane) == ["published"], "a turn end after the stop is not a missed one"


def test_a_lane_with_no_turn_end_yet_and_one_not_claude_are_unknown(pc: Pc) -> None:
    pc.lane(5)
    pc.lane(60, sid="pi-lane", number=13, agent="pi")
    pc.mark(20, ".turn-end-pi-lane")
    pc.handled(19)
    fresh, pi = pc.trail()["lanes"]
    assert (fresh["cause"], fresh["why"], fresh["turns"]) == ("unknown", "no turn end yet", [])
    assert pi["cause"] == "unknown" and "only a Claude lane" in pi["why"]
    assert _verdicts(pi) == ["published"]


def test_two_conversations_that_both_fit_name_neither(pc: Pc) -> None:
    pc.lane(100, 60)
    twin = pc.transcripts / "twin.jsonl"
    twin.write_bytes((pc.transcripts / f"{SID}.jsonl").read_bytes())
    os.utime(twin, (NOW.timestamp(), NOW.timestamp()))
    assert "could not be told apart" in pc.only()["why"]
    pc.state.write_text(json.dumps({"c": {
        "launcher_session_id": SID, "status": "working", "updated_at": _iso(NOW),
        "transcript_path": str(twin)}}), encoding="utf-8")
    assert pc.only()["cause"] == "A", "the live session's own row names its conversation"


def _break(pc: Pc, monkeypatch: Any, source: str) -> None:
    if source == "turn-end stamps":
        real = Path.iterdir
        monkeypatch.setattr(Path, "iterdir", lambda p: (_ for _ in ()).throw(PermissionError()) if p == pc.inbox else real(p))
    elif source == "doorbell log":
        pc.doorbell.unlink()
    elif source == "chief mailbox":
        (pc.inbox / "1-x.json").write_text("{", encoding="utf-8")
    elif source == "lane marks":
        pc.registry.write_text("{", encoding="utf-8")


@pytest.mark.parametrize("source", ["turn-end stamps", "doorbell log", "chief mailbox", "lane marks"])
def test_an_unreadable_source_is_named_and_makes_a_clean_lane_unknown(pc: Pc, monkeypatch, source: str) -> None:
    pc.lane(100, 60)
    pc.mark(60)
    pc.handled(59)
    assert (pc.only()["cause"], pc.trail()["unreadable"]) == ("B", [])
    _break(pc, monkeypatch, source)
    trail = pc.trail()
    assert source in trail["unreadable"]
    assert [lane["cause"] for lane in trail["lanes"]] == ["unknown"]


def test_a_doorbell_log_that_does_not_reach_back_is_not_a_clean_read(pc: Pc, monkeypatch) -> None:
    pc.lane(100, 60)
    pc.mark(60)
    pc.handled(59)
    monkeypatch.setattr(wake_trail, "_LOG_TAIL_BYTES", 150)
    assert "doorbell log" in pc.trail()["unreadable"]


def test_an_unknown_drop_rule_still_calls_a_later_turn_end_not_published(pc: Pc) -> None:
    pc.debounce = None
    pc.lane(100, 61, 60.5)
    pc.mark(61)
    lane = pc.only()
    assert (lane["cause"], _verdicts(lane)[0]) == ("A", "not published")
    assert pc.trail()["unreadable"] == ["the hook's drop rule"]


def test_the_newest_lanes_are_kept_and_the_rest_counted(pc: Pc) -> None:
    for n in range(wake_trail.MAX_LANES + 2):
        pc.lane(100 - n, sid=f"lane{n:04d}", number=n + 1)
    trail = pc.trail()
    assert (len(trail["lanes"]), trail["more"]) == (wake_trail.MAX_LANES, 2)
    assert trail["lanes"][0]["lane"] == f"demo#{wake_trail.MAX_LANES + 2}"


def test_the_trail_covers_only_the_window_asked_for(pc: Pc) -> None:
    for number, minutes_ago in enumerate((10, 50, 170, 200), start=1):
        pc.lane(300 + 5 * number, minutes_ago, sid=f"lane{minutes_ago}", number=number)
        pc.mark(minutes_ago, f".turn-end-lane{minutes_ago}")
    shown = {}
    for minutes in log_window.WINDOWS_MINUTES:
        trail = pc.trail(minutes)
        assert (trail["built_at"], trail["minutes"]) == ("2026-03-04T12:00:00", minutes)
        shown[minutes] = [lane["turns"][0]["at"][11:16] for lane in trail["lanes"]]
    assert shown == {15: ["11:50"], 60: ["11:50", "11:10"], 180: ["11:50", "11:10", "09:10"]}


def test_a_lane_that_only_ended_in_the_window_does_not_claim_it_never_had_a_turn(pc: Pc) -> None:
    pc.lane(120, 100)
    pc.mark(100)
    pc.mark(5, f".session-end-{SID}.stamp")
    lane = pc.only(15)
    assert (lane["turns"], lane["why"]) == ([], "no turn end in this window")

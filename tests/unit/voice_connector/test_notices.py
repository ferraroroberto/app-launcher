"""The proactive update watcher and its queue: each kind fires only while its
switch is on, a first read only learns, a failed read is not every session
ending, and no tool call or intermediate step ever becomes a notice."""

from __future__ import annotations

import pytest

from src.voice_connector.standing.config import NOTIFY_KINDS, parse
from src.voice_connector.standing.notices import NoticeQueue, Watcher
from tests._voice_launcher import (
    CHIEF_SID,
    LANE_SID,
    FakeLauncher,
    Transcript,
    card,
    row,
)

ALL = frozenset(NOTIFY_KINDS)
WAITING = "waiting_on_roberto"  # term-name-exempt: the plan format's own field name


@pytest.fixture
def launcher():
    f = FakeLauncher()
    f.sessions = [row(CHIEF_SID, label="chief"), row(LANE_SID, manual_title="Lane")]
    f.cards = [card(CHIEF_SID, "idle"), card(LANE_SID, "working")]
    f.chief_plan = {"state": "ok", WAITING: [], "answered": []}
    return f


def _events(launcher):
    """Each kind's change, applied to the fake launcher."""
    def turn_ended():
        launcher.cards[1] = card(LANE_SID, "idle-finished")

    def message():
        launcher.owner_items = [{"ref": "demo#7", "title": "Check the export"}]
        launcher.chief_plan[WAITING] = [{"id": "q1", "question": "Ship it?"}]
        launcher.cards[1] = card(LANE_SID, "awaiting-decision", decision="question",
                                 summary={"needs": "Which colour?"})

    def action():
        launcher.cards[1] = card(LANE_SID, "awaiting-decision", decision="permission",
                                 summary={"needs": "Run the migration"})
    return {"turn_ended": turn_ended, "message": message, "action": action}


def _run(launcher, kinds, change):
    queue = NoticeQueue()
    watcher = Watcher(launcher.get, queue, frozenset(kinds))
    watcher.poll()  # learns what is there
    change()
    watcher.poll()
    return queue.take()


@pytest.mark.parametrize("kind", NOTIFY_KINDS)
def test_each_kind_fires_only_while_its_switch_is_on(launcher, kind):
    noticed = _run(launcher, {kind}, _events(launcher)[kind])
    assert noticed and {n["kind"] for n in noticed} == {kind}


@pytest.mark.parametrize("kind", NOTIFY_KINDS)
def test_a_kind_switched_off_stays_silent(launcher, kind):
    assert _run(launcher, ALL - {kind}, _events(launcher)[kind]) == []


def test_nothing_on_reads_nothing(launcher):
    watcher = Watcher(launcher.get, NoticeQueue(), frozenset())
    assert watcher.poll() == 0 and launcher.calls == []


def test_the_notices_say_what_happened(launcher):
    events = _events(launcher)
    texts = [n["text"] for n in _run(launcher, ALL, lambda: (events["message"](),))]
    assert "An owner check waits: demo#7: Check the export" in texts
    assert "The chief asks: Ship it?" in texts
    assert "Lane asks you: Which colour?" in texts
    launcher.sessions = [launcher.sessions[0]]
    assert _run(launcher, {"turn_ended"}, lambda: launcher.sessions.pop())[0]["text"] == "The chief ended."


def test_a_first_read_and_a_failed_read_queue_nothing(launcher):
    queue = NoticeQueue()
    watcher = Watcher(launcher.get, queue, ALL)
    launcher.cards[1] = card(LANE_SID, "idle")
    assert watcher.poll() == 0
    launcher.down = True
    assert watcher.poll() == 0
    launcher.down = False
    assert watcher.poll() == 0 and queue.take() == []


def test_no_tool_call_or_intermediate_step_is_ever_pushed(launcher):
    """A session running tools, its status steps changing and a pending tool
    call are the low-level chatter the owner never hears."""
    queue = NoticeQueue()
    watcher = Watcher(launcher.get, queue, ALL)
    t = launcher.transcripts.setdefault(LANE_SID, Transcript())
    watcher.poll()
    for step in ("Running Bash", "Locate the resume route", "Reading a file"):
        t.activity = {"working": True, "last": step, "since": None}
        t.add("tool_use", step)
        launcher.cards[1] = card(LANE_SID, "tool-pending")
        watcher.poll()
        launcher.cards[1] = card(LANE_SID, "working")
        watcher.poll()
    assert queue.take() == []
    assert not any("/transcript" in path for path in launcher.paths)


def test_the_queue_hands_each_notice_out_once_and_drops_stale_ones():
    now = [0.0]
    queue = NoticeQueue(cap=2, ttl_s=60, clock=lambda: now[0])
    for i in range(3):
        queue.add("turn_ended", f"n{i}")
    assert [n["text"] for n in queue.take()] == ["n1", "n2"]
    assert queue.take() == []
    queue.add("action", "old")
    now[0] = 61
    assert queue.take() == []
    with pytest.raises(ValueError):
        queue.add("step", "Running Bash")


def test_only_a_literal_true_switches_a_kind_on():
    cfg = parse({"notify": {"turn_ended": True, "message": "yes", "action": 1, "steps": True}})
    assert cfg.notify == frozenset({"turn_ended"})

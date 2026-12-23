"""POST /api/claude-code/sessions/{sid}/input with ``await_ready``: a send into a
session that is still booting waits for it, and its turn is confirmed (#3213).

The fake lane swallows a submit sent before its Remote Control card is printed,
as a booting ``claude --remote-control`` does, and leaves the text in its
composer.
"""

from __future__ import annotations

import threading
import time
from types import SimpleNamespace

import pytest

SID = "a0b120bc-1111-2222-3333-444444444444"
URL = f"/api/claude-code/sessions/{SID}/input"
CARD = ("/remote-control is active\n"
        "https://claude.ai/code/session_ABCDEFGHIJKLMNOPQRSTUVWX\n")


class Lane:
    """A fake session-host session: input is typed, and a submit lands only once booted."""

    def __init__(self, *, age_s: float = 0.0, flags: str = "--remote-control --model opus") -> None:
        self.started_at = time.time() - age_s
        self.flags = flags
        self.booted = age_s > 0
        self.composer = False
        self.taking = False
        self.sent: list = []
        self.drop_submits = 0
        self.host_says_ok = False
        self.last_output_at = time.time()
        self.title = ""
        self.spins = False

    def get_session(self, port, sid):
        if self.taking:
            self.last_output_at = time.time()
        return {"alive": True, "output_chars": 10, "agent": "claude", "flags": self.flags,
                "started_at": self.started_at, "composer_dirty": self.composer,
                "last_output_at": self.last_output_at,
                "live_title": "◐ task" if self.taking and self.spins else self.title}

    def send_input(self, port, sid, data, submit=True):
        self.sent.append(data)
        if data:
            self.composer = True
        landed = False
        if submit and self.composer and self.booted:
            if self.drop_submits > 0:
                self.drop_submits -= 1
            else:
                self.composer, self.taking, landed = False, True, True
        # The host cannot tell a landed submit from a swallowed one after the fact.
        return {"reason": "ok" if self.host_says_ok and landed else "unconfirmed", "submit_state": "unconfirmed"}


@pytest.fixture
def lane_env(webapp_client, _bypass_gate, monkeypatch, tmp_path):
    from app.webapp import session_delivery
    from app.webapp.routers.board import board_spawn

    for name, value in {
        "DISPATCH_SETTLE_S": 0.0, "DISPATCH_POLL_S": 0.01, "PTY_QUIESCENT_STABLE_S": 0.05,
        "PTY_QUIESCENT_POLL_S": 0.01, "AGY_CARD_CAP_S": 2.0, "LAUNCH_ACTIVE_S": 0.05,
        "LAUNCH_CONFIRM_CAP_S": 0.4, "LAUNCH_CONFIRM_POLL_S": 0.02,
    }.items():
        monkeypatch.setattr(board_spawn, name, value)
    monkeypatch.setattr(session_delivery, "TITLE_WATCH_S", 0.05)
    monkeypatch.setattr(session_delivery, "TITLE_POLL_S", 0.01)
    card = tmp_path / "lane.transcript"
    monkeypatch.setattr(board_spawn.audit, "transcript_path", lambda sid: card)

    def make(lane: Lane, *, card_after_s: float = 0.3):
        fake = SimpleNamespace(get_session=lane.get_session, send_input=lane.send_input,
                               INPUT_DEFERRED="deferred", SessionHostError=Exception)
        monkeypatch.setattr(session_delivery, "session_client", fake)
        monkeypatch.setattr(board_spawn, "session_client", fake)

        def boot():
            card.write_text(CARD)
            lane.booted = True
        if not lane.booted:
            threading.Timer(card_after_s, boot).start()
        return lane

    client = webapp_client[0]

    def send(**extra):
        return client.post(URL, json={"data": "do the task", "submit": True, "await_ready": True, **extra})

    return SimpleNamespace(make=make, send=send)


def test_a_send_to_a_booting_session_waits_for_it_and_starts_the_turn(lane_env):
    lane = lane_env.make(Lane())
    resp = lane_env.send()
    assert resp.status_code == 200
    assert resp.json()["reason"] == "ok" and resp.json()["turn_started"] is True
    assert lane.sent == ["do the task"] and lane.taking


def test_a_dropped_submit_is_repeated_once_bare_never_retyped(lane_env):
    lane = lane_env.make(Lane(age_s=5), card_after_s=0)
    lane.drop_submits = 1
    resp = lane_env.send()
    assert resp.json()["reason"] == "ok" and resp.json()["resubmitted"] is True
    assert lane.sent == ["do the task", ""] and lane.taking


def test_a_submit_dropped_twice_says_the_text_is_in_the_box_and_stops_there(lane_env):
    lane = lane_env.make(Lane(age_s=5), card_after_s=0)
    lane.drop_submits = 2
    body = lane_env.send().json()
    assert body["reason"] == "not_started" and body["composer_dirty"] is True
    assert lane.sent == ["do the task", ""] and not lane.taking


def test_a_session_past_its_boot_window_is_not_waited_on(lane_env):
    lane = lane_env.make(Lane(age_s=3600))
    # No card ever prints, so a wait on one would hold this send to the cap.
    began = time.monotonic()
    assert lane_env.send().json()["reason"] == "ok"
    assert time.monotonic() - began < 1.0 and lane.sent == ["do the task"]


@pytest.mark.parametrize("before, spins, watched", [
    ("✳ task", True, False),   # idle, then the spinner: the turn start itself
    ("✳ task", False, True),   # the title never moves: the output watch decides
    ("◐ task", True, True),    # already spinning: another turn's spinner proves nothing
])
def test_a_turn_start_in_the_title_confirms_without_the_output_watch(
    lane_env, monkeypatch, before, spins, watched,
):
    from app.webapp.routers.board import board_spawn

    lane = lane_env.make(Lane(age_s=3600))
    lane.title, lane.spins = before, spins
    real, watches = board_spawn._launch_turn_started, []

    async def watch(*args):
        watches.append(args)
        return await real(*args)

    monkeypatch.setattr(board_spawn, "_launch_turn_started", watch)
    body = lane_env.send().json()
    assert body["reason"] == "ok" and body["turn_started"] is True
    assert bool(watches) is watched and lane.sent == ["do the task"]


def test_an_idle_title_that_never_spins_still_says_not_started(lane_env):
    lane = lane_env.make(Lane(age_s=3600))
    lane.title, lane.spins, lane.drop_submits = "✳ task", True, 2
    assert lane_env.send().json()["reason"] == "not_started"
    assert lane.sent == ["do the task", ""] and not lane.taking


def test_a_send_the_host_vouches_for_is_not_watched_again(lane_env):
    lane = lane_env.make(Lane(age_s=3600))
    lane.host_says_ok = True
    body = lane_env.send().json()
    assert body["reason"] == "ok" and "turn_started" not in body and lane.sent == ["do the task"]


def test_a_send_without_await_ready_is_forwarded_as_before(webapp_client, _bypass_gate):
    client, _, overrides = webapp_client
    client.post(URL, json={"data": "hello", "submit": True})
    calls = overrides["session"].send_input.call_args_list
    assert [c.args for c in calls] == [(8446, SID, "hello", True)]

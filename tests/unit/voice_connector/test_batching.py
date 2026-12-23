"""Batch confirm: which held answers may be confirmed together, the switch read
from the config, and the read-back store's batch half."""

from __future__ import annotations

import pytest

from src.voice_connector.guard import batching
from src.voice_connector.guard.guards import CONFIRM_TTL_S, ReadBack
from src.webapp_config import WebappConfig


def _owner(answer: str) -> dict:
    return {"kind": "owner", "ref": "app-launcher#40", "answer": {"answer": answer}}


@pytest.mark.parametrize("answer", ["validated", "done", "pending"])
def test_a_routine_owner_check_answer_is_batchable(answer):
    assert batching.batchable("answer_chief", _owner(answer))


@pytest.mark.parametrize("tool,arguments", [
    ("answer_chief", _owner("problem")),
    ("answer_chief", _owner("pause")),
    ("answer_chief", _owner("close")),
    ("answer_chief", {"kind": "question", "key": "q"}),
    ("stop_session", {"session_id": "x"}),
    ("dispatch_issue", {"mode": "yolo"}),
    ("answer_permission", {"answer": "allow"}),
    ("home_run_action", _owner("validated")),
])
def test_everything_else_keeps_its_own_read_back(tool, arguments):
    assert not batching.batchable(tool, arguments)


def test_the_switch_is_on_by_default_and_off_when_unreadable_or_off():
    assert batching.is_on(WebappConfig())
    assert not batching.is_on(WebappConfig(chief_voice_batch_confirm=False))
    broken = WebappConfig()
    broken.load_error = "unreadable"
    assert not batching.is_on(broken)

    def boom():
        raise OSError("gone")
    assert batching.enabled(boom) is False


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def test_take_batch_takes_only_this_vendors_batchable_holds_once():
    clock = Clock()
    rb = ReadBack(clock=clock)
    a = rb.hold("grok", "answer_chief", _owner("validated"), "A", batchable=True)["confirm_id"]
    rb.hold("claude", "answer_chief", _owner("validated"), "other vendor", batchable=True)
    stop = rb.hold("grok", "stop_session", {}, "Stop")
    b = rb.hold("grok", "answer_chief", _owner("done"), "B", batchable=True)["confirm_id"]
    assert [k for k, _ in rb.take_batch("grok")] == [a, b]
    assert rb.take_batch("grok") == []
    assert [h.summary for h in rb.waiting("grok")] == ["Stop"]
    assert rb.take("grok", stop["confirm_id"]).tool == "stop_session"


def test_a_new_batchable_hold_restarts_the_clock_on_the_others():
    clock = Clock()
    rb = ReadBack(clock=clock)
    rb.hold("grok", "answer_chief", _owner("validated"), "A", batchable=True)
    rb.hold("grok", "stop_session", {}, "Stop")
    clock.now += CONFIRM_TTL_S - 1
    rb.hold("grok", "answer_chief", _owner("done"), "B", batchable=True)
    clock.now += 2
    assert [h.summary for _k, h in rb.take_batch("grok")] == ["A", "B"]
    # The stop's own minute was not extended.
    assert rb.waiting("grok") == []


def test_only_a_batchable_hold_tells_the_assistant_about_confirm_all():
    rb = ReadBack()
    assert "confirm_all" in rb.hold("grok", "answer_chief", _owner("done"), "A", batchable=True)["message"]
    assert "confirm_all" not in rb.hold("grok", "answer_chief", _owner("done"), "A")["message"]

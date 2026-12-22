"""The likely cause read from an evidence bundle, one synthetic bundle per cause."""

from __future__ import annotations

import pytest

from src.monitoring import failure_cause as fc

ALIVE = {"state": "alive"}
SILENT = {"state": "no answer"}
WEDGED = {"process": ALIVE, "port": "accepted", "version": SILENT, "network": {"state": "up"},
          "machine": {"cpu_percent": 12.0, "busy_for_s": 0, "free_percent": 40.0}}


@pytest.mark.parametrize("changes, code, text", [
    ({"process": {"state": "exited", "exit_code": 3}, "port": "refused"}, fc.EXITED, "Webapp process exited (code 3)"),
    ({"process": {"state": "exited"}}, fc.EXITED, "Webapp process exited; its port is held by another process"),
    ({"machine": {"cpu_percent": 98.2, "busy_for_s": 900}, "stall": "a.py:1 b"}, fc.PC_BUSY,
     "PC busy: CPU 98% for 15 min"),
    ({"machine": {"cpu_percent": 20.0, "free_percent": 2.0}}, fc.LOW_MEMORY, "PC low on memory: 2% free"),
    ({"stall": "a.py:1 b"}, fc.STUCK, "Process alive, stuck in a.py:1 b"),
    ({"port": "refused"}, fc.PORT_REFUSED, "Port refused: process alive, not listening"),
    ({"port": "refused", "process": {"state": "unknown"}}, fc.PORT_REFUSED, "Port refused: no webapp process seen"),
    ({"version": {"state": "answered", "ms": 2400}}, fc.SLOW, "Too slow: it answered in 2.4s"),
    ({"network": {"state": "down"}}, fc.NETWORK_DOWN, "Network down"),
    ({}, fc.UNKNOWN, "Cause unknown: process alive, no answer"),
    ({"network": {"state": "unknown"}, "machine": {}}, fc.UNKNOWN, "Cause unknown: process alive, no answer"),
    ({"version": {"state": "answered", "ms": 40}}, fc.UNKNOWN, "Cause unknown: it answered when checked"),
    ({"port": None}, fc.UNKNOWN, "Cause unknown: port not readable"),
])
def test_each_cause_is_named(changes, code, text):
    assert fc.classify({**WEDGED, **changes}) == fc.Cause(code, text)


def test_no_evidence_at_all_is_unknown():
    assert fc.classify({}).code == fc.UNKNOWN
    assert fc.still_failing({}) == "unknown"


def test_what_still_fails_names_every_part():
    assert fc.still_failing(WEDGED) == "port open, no answer"
    assert fc.still_failing({
        "process": {"state": "exited", "exit_code": 1}, "port": "refused",
        "machine": {"cpu_percent": 95.0}, "network": {"state": "down"},
    }) == "webapp process exited (code 1), port refused, PC busy: CPU 95%, network down"

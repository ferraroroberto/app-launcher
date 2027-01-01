"""The facts behind the header's health light: what is amber, red, unknown and good.

A fact that could not be read is never good. The ring lines are written by the real
``chief_doorbell.ring``, so its wording and the reader's cannot drift apart.
"""
from __future__ import annotations

import json
import logging
import threading
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

from app.webapp import chief_doorbell
from app.webapp.routers import misc
from src.clients.session import SessionHostError
from src.monitoring import heal_incidents, launcher_health, log_window
from src.supervisor import DOWN, OK, UNKNOWN, Probe

_NOW = datetime(2026, 1, 15, 12, 0, 0).astimezone()
_ON = SimpleNamespace(session_host_port=1, chief_doorbell=True, chief_fallback_minutes=0)
_OFF = SimpleNamespace(session_host_port=1, chief_doorbell=False, chief_fallback_minutes=0)
_SKIP = "🔕 chief fallback skip: rang within the last period (idle=True)"


async def _ring_line(caplog, why: str, taken: bool) -> str:
    def send(*_a):
        if not taken:
            raise SessionHostError("refused", status=403)
        return {"reason": "ok", "delivered": True, "submit_state": "confirmed"}

    caplog.clear()
    with caplog.at_level(logging.INFO, logger=chief_doorbell.logger.name):
        await chief_doorbell.ring(
            _ON, chief_doorbell.Observation(pending=1, chief_sid="chief"), why,
            send_fn=send, record_fn=lambda *_a, **_k: True)
    return caplog.records[-1].getMessage()


@pytest.fixture
async def box(tmp_path, monkeypatch, caplog):
    incidents = tmp_path / "self-heal-incidents.json"
    monkeypatch.setattr(heal_incidents, "STORE", incidents)
    monkeypatch.setattr(log_window, "LOG_DIR", tmp_path)
    monkeypatch.setattr(misc, "session_host_against_webapp",
                        lambda _port: {"git_sha": "abc1234", "freshness": "fresh"})
    log_file = tmp_path / launcher_health.DOORBELL_LOG_NAME

    def log(*lines):
        log_file.write_text(
            "".join(f"{_NOW - timedelta(minutes=m):%Y-%m-%d %H:%M:%S},000 [INFO] {line}\n" for m, line in lines),
            encoding="utf-8")

    def restarted(at):
        row = heal_incidents.Incident(at=at, trigger="t", health="wedged", failed_probes=3,
                                      outcome="came-back", cause="PC busy")
        incidents.write_text(json.dumps([vars(row)]), encoding="utf-8")

    def read(cfg=_ON, host=OK):
        return launcher_health.read(cfg, probe=lambda _port: Probe(host, "said so"), now=_NOW)

    rang = await _ring_line(caplog, "doorbell", True)
    fallback = await _ring_line(caplog, "fallback (1 free slot(s) while 27 plan row(s) queued)", True)
    lost = await _ring_line(caplog, "doorbell", False)
    log((90, lost), (30, rang), (20, fallback), (5, _SKIP))
    return SimpleNamespace(log=log, restarted=restarted, read=read, incidents=incidents,
                           log_file=log_file, rang=rang, lost=lost)


async def test_all_read_and_fine_is_ok_and_a_failure_over_an_hour_old_is_forgotten(box):
    box.restarted(f"{_NOW - timedelta(minutes=61):%Y-%m-%dT%H:%M:%S}")  # the tray writes local time
    facts = box.read()
    assert facts["level"] == "ok"
    assert facts["restart"]["state"] == "old"
    assert facts["doorbell"] == {"state": "ok", "failed": 0, "rings": 2}


async def test_a_forced_restart_this_hour_is_amber_with_its_cause(box):
    box.restarted(f"{_NOW - timedelta(minutes=59):%Y-%m-%dT%H:%M:%S}")
    facts = box.read()
    assert facts["level"] == "attention"
    assert (facts["restart"]["state"], facts["restart"]["cause"]) == ("recent", "PC busy")
    assert datetime.fromisoformat(facts["restart"]["at"]) == _NOW - timedelta(minutes=59)


async def test_a_failed_ring_this_hour_is_amber_even_once_the_bell_is_off(box):
    box.log((50, box.lost), (40, box.rang))
    for cfg in (_ON, _OFF):
        facts = box.read(cfg)
        assert facts["level"] == "attention"
        assert (facts["doorbell"]["failed"], facts["doorbell"]["rings"]) == (1, 2)
        assert facts["doorbell"]["last_why"] == "the session host refused the call"
        assert datetime.fromisoformat(facts["doorbell"]["last_failed_at"]) == _NOW - timedelta(minutes=50)


async def test_a_session_host_down_is_red_over_everything_else(box):
    box.log((5, box.lost))
    assert box.read(host=DOWN)["level"] == "danger"


async def test_what_could_not_be_read_is_unknown_never_ok(box, monkeypatch):
    assert box.read(host=UNKNOWN)["level"] == "unknown"

    box.incidents.write_text("{not json", encoding="utf-8")
    assert box.read()["restart"] == {"state": "unknown"}
    assert box.read()["level"] == "unknown"
    box.restarted("no time")
    assert box.read()["level"] == "unknown"
    box.incidents.unlink()
    assert box.read()["restart"] == {"state": "none"}

    # Only part of the hour fits the read: no failure seen is not "none happened".
    monkeypatch.setattr(launcher_health, "LOG_TAIL_BYTES", 200)
    box.log(*((m, _SKIP) for m in range(50, 0, -1)))
    assert box.read()["doorbell"]["state"] == "unknown"

    box.log_file.unlink()
    assert box.read()["level"] == "unknown"
    # Off with no log is a bell that never rang, not a failed read.
    assert box.read(_OFF)["doorbell"] == {"state": "off"}
    assert box.read(_OFF)["level"] == "ok"


async def test_the_load_route_never_waits_for_the_facts(monkeypatch):
    release = threading.Event()

    def held(_cfg):
        release.wait(10)
        return {"level": "ok", "why": None}

    monkeypatch.setattr(launcher_health, "read", held)
    # Never the live hub.
    monkeypatch.setattr("src.monitoring.lane_load.machine", lambda base_url: {"state": "unknown"})
    app = SimpleNamespace(state=SimpleNamespace(webapp_config=_ON))
    request = SimpleNamespace(app=app)
    try:
        first = await misc.system_load_reading(request)
        assert first["launcher"] == {"level": "unknown", "why": "warming"}
        assert first["cpu"] == {"state": "unknown"} and "cpu_percent" not in first
    finally:
        release.set()
    await misc.launcher_health_cache(app).get()
    assert (await misc.system_load_reading(request))["launcher"]["level"] == "ok"

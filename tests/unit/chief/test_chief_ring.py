"""Whether a typed doorbell line reached the chief, and the plain reason when it did not."""

from __future__ import annotations

import logging
from pathlib import Path

import pytest

from app.webapp import chief_doorbell as bell_mod
from app.webapp.chief_doorbell import Doorbell, SkipLog, tick_once
from src.clients import session as session_client
from tests.unit.chief.test_chief_doorbell import _cfg, _Clock, _obs, _run_ticks, _setup

#: What the host answers for every line under its bulk threshold, landed or not.
_UNVERIFIED = {"reason": "unverified", "delivered": True, "submit_state": "unconfirmed"}


class TestLanding:
    """The host cannot confirm a line this short, so the chief's own turn is the proof."""

    async def _ring(self, tmp_path, monkeypatch, after_send):
        monkeypatch.setattr(bell_mod, "LANDING_POLL_SECONDS", 0.01, raising=False)
        monkeypatch.setattr(bell_mod, "LANDING_SECONDS", 0.3, raising=False)
        cfg, _ = _setup(tmp_path, monkeypatch)

        def send(port, sid, data, submit=True):
            after_send(Path(cfg.sessions_state_file))
            return dict(_UNVERIFIED)

        clock, bell, skips = _Clock(), Doorbell(), SkipLog()
        for clock.t in (0.0, 3.0):
            decision = await tick_once(
                cfg, bell, skips, now=clock, send_fn=send, record_fn=lambda *a, **k: True)
        return decision

    async def test_an_unverified_ring_that_starts_a_turn_rang(self, tmp_path, monkeypatch, caplog):
        def chief_works(state):
            state.write_text(state.read_text("utf-8").replace("needs-you", "working"), "utf-8")

        with caplog.at_level(logging.INFO, logger=bell_mod.logger.name):
            assert await self._ring(tmp_path, monkeypatch, chief_works) == "ring"
        assert "chief doorbell rang, chief started a turn" in caplog.text
        assert "not delivered" not in caplog.text

    @pytest.mark.parametrize("after_send", [
        lambda state: None,
        lambda state: state.with_name("chief-inbox").rename(state.with_name("gone")),
    ], ids=["still idle", "mail gone but no turn"])
    async def test_a_ring_with_no_turn_after_it_is_not_delivered(
            self, tmp_path, monkeypatch, caplog, after_send):
        with caplog.at_level(logging.INFO, logger=bell_mod.logger.name):
            assert await self._ring(tmp_path, monkeypatch, after_send) == "ring not delivered"
        assert "host=abc1234/fresh why=[typed, but the chief started no turn]" in caplog.text
        assert " rang" not in caplog.text

    @pytest.mark.parametrize("before, after, elapsed, started", [
        (dict(), dict(status="working"), 1, True),
        (dict(), dict(status="unknown"), 9, False),
        (dict(), dict(status="working", chief_sid="another"), 9, False),
        # A stuck label proves nothing by itself: only output well past the line's own echo does.
        (dict(status="working"), dict(status="working", output_age=8.0), 9, False),
        (dict(status="working"), dict(status="working", output_age=1.0), 9, True),
        (dict(status="working"), dict(status="working", output_age=None), 9, False),
    ])
    def test_what_counts_as_a_turn(self, before, after, elapsed, started):
        assert bell_mod._chief_took_line(_obs(**before), _obs(**after), elapsed) is started


@pytest.mark.parametrize("status, why", [
    (403, "the session host refused the call; the session host is older than the webapp: restart it"),
    # A chief that is not taking input says nothing about the host's build.
    (409, "the chief is not accepting input"),
])
async def test_a_refusing_older_host_is_named_with_its_class_and_build(caplog, host_build, status, why):
    def refuse():
        raise session_client.SessionHostError("no", status=status)

    host_build["freshness"] = "stale-relevant"
    with caplog.at_level(logging.WARNING, logger=bell_mod.logger.name):
        await _run_ticks(_cfg(), _obs(), ticks=2, send=refuse)
    assert f"ring failed: SessionHostError status={status} no" in caplog.text
    assert f"host=abc1234/stale-relevant why=[{why}]" in caplog.text


@pytest.mark.parametrize("body, why", [
    ({"reason": "ok"}, "the session host sent no delivery verdict"),
    ({"reason": "deferred", "delivered": False, "submit_state": "pending"},
     "typed, but still waiting for the chief to settle"),
    ({"reason": "defer_timeout", "delivered": False, "submit_state": "not_submitted"},
     "typed, but the chief did not take the Enter"),
])
async def test_a_line_the_host_did_not_submit_is_not_delivered(caplog, body, why):
    with caplog.at_level(logging.WARNING, logger=bell_mod.logger.name):
        decisions, _sends, _ = await _run_ticks(_cfg(), _obs(), ticks=2, send=lambda: body)
    assert decisions[1] == "ring not delivered"
    assert f"why=[{why}]" in caplog.text

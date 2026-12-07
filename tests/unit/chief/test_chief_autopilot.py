"""The chief tick's autopilot step: when it spawns fleet-config's close-out
pass, with which flags, and what an unknown pass leaves behind.

A fake runner and a fake clock throughout; nothing spawns a process.
"""

from __future__ import annotations

import functools
import json
import logging
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.webapp import chief_fallback as fb
from app.webapp.chief_doorbell import Observation, SkipLog
from app.webapp.chief_fallback import Facts, Fallback
from src.chief import autopilot
from src.chief.autopilot import RECHECK_SECONDS, AutopilotCheck
from src.chief.reminders import ReminderCheck

LOG = logging.getLogger("test.autopilot")
DONE = (0, "AUTOPILOT_EVENT id=a ref=r#1 action=closed reason=ok\nAUTOPILOT=done closed=1 left=0 unknown=0\n", "")


class _Clock:
    def __init__(self) -> None:
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t


class _Runner:
    def __init__(self, *answers) -> None:
        self.answers = list(answers) or [DONE]
        self.calls = []

    def __call__(self, fleet_config_dir, args):
        self.calls.append(args)
        answer = self.answers[min(len(self.calls), len(self.answers)) - 1]
        if isinstance(answer, BaseException):
            raise answer
        return answer


def _cfg(tmp_path: Path, mode="on", **kw) -> SimpleNamespace:
    base = dict(chief_autopilot=mode, chief_inbox_dir=str(tmp_path / "inbox"),
                chief_plan_file=str(tmp_path / "plan.json"), fleet_config_dir=str(tmp_path / "fleet"),
                chief_fallback_minutes=30)
    return SimpleNamespace(**{**base, **kw})


def _event(tmp_path: Path, stamp: int, kind: str = "turn-end") -> None:
    inbox = tmp_path / "inbox"
    inbox.mkdir(exist_ok=True)
    (inbox / f"{stamp}-ev{stamp}.json").write_text(json.dumps({"kind": kind}), encoding="utf-8")


def _check(*answers):
    runner, clock = _Runner(*answers), _Clock()
    return AutopilotCheck(clock=clock, run=runner), runner, clock


@pytest.mark.parametrize("mode", ["off", "bogus", "", 3, None, "ON"])
def test_off_or_unreadable_spawns_nothing(tmp_path, mode):
    _event(tmp_path, 1)
    check, runner, _ = _check()
    assert check.step(_cfg(tmp_path, mode), (2, 1, True), LOG) == "off"
    assert runner.calls == []


def test_a_missing_switch_reads_as_off(tmp_path):
    cfg = _cfg(tmp_path)
    del cfg.chief_autopilot
    assert autopilot.autopilot_mode(cfg) == "off"


@pytest.mark.parametrize("mode, dry", [("dry-run", True), ("on", False)])
def test_the_mode_picks_the_flag(tmp_path, mode, dry):
    _event(tmp_path, 1)
    check, runner, _ = _check()
    assert check.step(_cfg(tmp_path, mode), None, LOG) == "done"
    (args,) = runner.calls
    assert args[0] == "autopilot"
    assert ("--dry-run" in args) is dry
    assert args[args.index("--plan-file") + 1] == str(tmp_path / "plan.json")
    assert args[args.index("--inbox") + 1] == str(tmp_path / "inbox")


@pytest.mark.parametrize("slots", [None, (0, 2, None), (2, 0, None), (2, 1, False)])
def test_a_quiet_tick_spawns_nothing(tmp_path, slots):
    _event(tmp_path, 1, kind="job-failed")  # the chief's kind, never the autopilot's
    check, runner, _ = _check()
    assert check.step(_cfg(tmp_path), slots, LOG) == "quiet"
    assert runner.calls == []


def test_an_event_already_run_for_does_not_spawn_again(tmp_path):
    _event(tmp_path, 1)
    check, runner, clock = _check()
    assert check.step(_cfg(tmp_path), None, LOG) == "done"
    clock.t += RECHECK_SECONDS * 10
    assert check.step(_cfg(tmp_path), None, LOG) == "quiet"
    _event(tmp_path, 2, kind="session-end")
    assert check.step(_cfg(tmp_path), None, LOG) == "done"
    assert len(runner.calls) == 2


def test_free_slots_spawn_on_a_change_or_after_the_recheck(tmp_path):
    check, runner, clock = _check()
    cfg = _cfg(tmp_path)
    assert check.step(cfg, (1, 2, None), LOG) == "done"
    assert check.step(cfg, (1, 2, None), LOG) == "quiet"
    assert check.step(cfg, (1, 3, True), LOG) == "done"
    clock.t += RECHECK_SECONDS
    assert check.step(cfg, (1, 3, True), LOG) == "done"
    assert len(runner.calls) == 3


@pytest.mark.parametrize("answer, reason", [
    (subprocess.TimeoutExpired(["chief_ops.py"], 300), "did not finish (TimeoutExpired"),
    (FileNotFoundError("fleet-config's chief_ops.py or its .venv is missing"), "did not finish (FileNotFoundError"),
    ((1, "AUTOPILOT=done closed=0 left=0 unknown=1\n", ""), "exited 1; AUTOPILOT=done"),
    ((2, "", "invalid choice: 'autopilot'"), "exited 2 with no AUTOPILOT= line: invalid choice"),
])
def test_an_unknown_pass_is_logged_and_retried_only_after_the_recheck(tmp_path, caplog, answer, reason):
    _event(tmp_path, 1)
    check, runner, clock = _check(answer, DONE)
    cfg = _cfg(tmp_path)
    with caplog.at_level(logging.INFO, logger=LOG.name):
        assert check.step(cfg, None, LOG) == "unknown"
        assert check.step(cfg, None, LOG) == "quiet"
        clock.t += RECHECK_SECONDS
        assert check.step(cfg, None, LOG) == "done"
    warnings = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1 and "unknown" in warnings[0] and reason in warnings[0], warnings
    assert len(runner.calls) == 2


async def _tick(monkeypatch, cfg, facts, check: AutopilotCheck, rang: list) -> None:
    async def observe(c, plan=None, startable=None):
        return facts

    async def ring(c, obs, why, *, log):
        rang.append(why)
        return "ring"

    monkeypatch.setattr(fb, "tick_once", functools.partial(fb.tick_once, ring_fn=ring))
    await fb.tick_pass(cfg, Fallback(), SkipLog("fallback", fb.logger), ReminderCheck(),
                       autopilot=check, observe_fn=observe)


async def test_the_tick_hands_its_slot_reading_to_the_autopilot(tmp_path, monkeypatch):
    seen = []
    monkeypatch.setattr(AutopilotCheck, "step", lambda self, cfg, slots, log: seen.append(slots))
    facts = Facts(oldest_age=None, queued=2, free_slots=1, startable=None)
    await _tick(monkeypatch, _cfg(tmp_path), facts, AutopilotCheck(), [])
    assert seen == [(1, 2, None)]


async def test_a_failing_autopilot_never_costs_the_ring(tmp_path, monkeypatch, caplog):
    def boom(self, cfg, slots, log):
        raise RuntimeError("autopilot blew up")

    monkeypatch.setattr(AutopilotCheck, "step", boom)
    chief = Observation(pending=None, dirty=False, chief_sid="c", status="idle-finished", output_age=1.0)
    facts = Facts(oldest_age=31 * 60.0, queued=0, chief=chief)
    rang: list = []
    with caplog.at_level(logging.ERROR, logger=fb.logger.name):
        await _tick(monkeypatch, _cfg(tmp_path), facts, AutopilotCheck(), rang)
    assert len(rang) == 1 and rang[0].startswith("fallback (mailbox event waited")
    assert any("chief autopilot step failed" in r.getMessage() for r in caplog.records)

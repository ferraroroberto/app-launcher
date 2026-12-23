"""The chief tick's reminder step: when it calls fleet-config and what it hands over.

A temp plan, temp Job records and an injected clock. The CLI is a recording
fake except in the last test, which runs the sibling fleet-config's real
``plan fire-reminders`` against the temp plan.
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.webapp import chief_fallback as fb
from app.webapp.chief_doorbell import SkipLog
from src.chief.planning import reminders
from src.chief.planning.plan import read_plan_index
from src.jobs.history import history
from src.jobs.registry import config as jobs_config

NOW = datetime(2026, 12, 3, 12, 0, 0, tzinfo=timezone.utc)
SET_AT = "2026-12-03T09:00:00Z"
TIMED = {"id": "a" * 32, "ref": "example-app#1", "when": "2026-12-03T11:00:00Z",
         "note": "check it", "set_at": SET_AT}
AFTER = {"id": "b" * 32, "ref": "example-app#2", "when": "after-job:nightly",
         "note": "close it", "set_at": SET_AT}


def _plan(tmp_path: Path, *rows) -> Path:
    path = tmp_path / "chief-plan.json"
    doc = {"version": 1, "updated_at": SET_AT, "lanes": [], "queue": [], "reminders": list(rows)}
    doc["waiting_on_roberto"] = []  # term-name-exempt: the plan format's own field name
    path.write_text(json.dumps(doc), encoding="utf-8")
    return path


@pytest.fixture(autouse=True)
def nightly_job(tmp_path, monkeypatch):
    registry = tmp_path / "jobs.json"
    registry.write_text(json.dumps({"jobs": [{"id": "nightly", "name": "Nightly",
                                              "script_path": "nightly.py"}]}), encoding="utf-8")
    monkeypatch.setattr(jobs_config, "DEFAULT_JOBS_PATH", registry)
    monkeypatch.setattr(history, "JOBS_RUNS_DIR", tmp_path / "runs")


def _run(tmp_path: Path, run_id: str, status: str, finished: datetime) -> None:
    run_dir = tmp_path / "runs" / "nightly" / run_id
    run_dir.mkdir(parents=True)
    # The executor stamps naive local time.
    stamp = finished.astimezone().replace(tzinfo=None).isoformat(timespec="seconds")
    (run_dir / "run.json").write_text(json.dumps(
        {"status": status, "finished_at": stamp, "exit_code": int(status == "failed")}), encoding="utf-8")


@pytest.fixture
def calls(monkeypatch):
    made = []

    def fake(fleet_config_dir, args, stdin):
        made.append((args, json.loads(stdin)))
        return 0, "REMINDERS=evaluated fired=1 pending=0 unknown=0\n", ""

    monkeypatch.setattr(reminders, "_run_cli", fake)
    return made


def _step(check: reminders.ReminderCheck, path: Path, now: datetime = NOW) -> None:
    check.step("fleet", str(path), read_plan_index(path), now)


def _undetermined(caplog) -> list:
    return [r.getMessage() for r in caplog.records if "undetermined" in r.getMessage()]


def test_nothing_due_or_already_fired_makes_no_call(tmp_path, calls, caplog):
    later = {**TIMED, "when": "2026-12-03T13:00:00Z"}
    fired = {**TIMED, "id": "c" * 32, "fired_at": SET_AT}
    _run(tmp_path, "20261203T080000", "success", NOW - timedelta(hours=4))  # before set_at
    _run(tmp_path, "20261203T100000", "running", NOW)
    _run(tmp_path, "20261203T110000", "skipped", NOW)
    _step(reminders.ReminderCheck(), _plan(tmp_path, later, fired, AFTER))
    assert calls == [] and _undetermined(caplog) == []


def test_a_finished_run_after_set_at_calls_with_its_outcome_and_id(tmp_path, calls):
    _run(tmp_path, "20261203T100000", "failed", NOW - timedelta(hours=2))
    path = _plan(tmp_path, AFTER)
    _step(reminders.ReminderCheck(), path)
    (args, runs), = calls
    assert args == ["plan", "--plan-file", str(path), "fire-reminders",
                    "--now", "2026-12-03T12:00:00Z", "--runs", "-"]
    assert runs == {"nightly": [{"run_id": "20261203T100000", "outcome": "failed",
                                 "finished_at": "2026-12-03T10:00:00+00:00"}]}


def test_unreadable_facts_call_nothing_and_log_once(tmp_path, calls, caplog):
    caplog.set_level(logging.WARNING)
    (tmp_path / "runs" / "nightly" / "20261203T100000").mkdir(parents=True)  # no run.json
    unknown_job = {**AFTER, "id": "d" * 32, "when": "after-job:gone"}
    path = _plan(tmp_path, AFTER, unknown_job)
    check = reminders.ReminderCheck()
    _step(check, path)
    _step(check, path)
    logged = _undetermined(caplog)
    assert len(logged) == 2
    assert "1 unreadable run record(s) for job nightly" in logged[0]
    assert "no readable run records for job gone" in logged[1]

    path.write_text("{broken", encoding="utf-8")
    _step(check, path)
    assert "the chief plan is unreadable" in _undetermined(caplog)[-1]
    assert calls == []


@pytest.mark.parametrize("answer, expected", [
    ((2, "", "invalid choice: 'fire-reminders'"), "exited 2 with no REMINDERS= line"),
    ((1, "REMINDERS=unknown reason=busy lock\n", ""), "reason=busy lock"),
])
def test_a_call_that_establishes_nothing_is_logged(tmp_path, monkeypatch, caplog, answer, expected):
    monkeypatch.setattr(reminders, "_run_cli", lambda *a: answer)
    _step(reminders.ReminderCheck(), _plan(tmp_path, TIMED))
    assert expected in _undetermined(caplog)[0]


def _fleet_config() -> Path:
    # The sibling checkout, where src.webapp_config's default fleet_config_dir points.
    return Path(__file__).resolve().parents[4] / "fleet-config"


async def test_two_ticks_publish_each_due_reminder_exactly_once(tmp_path):
    fleet = _fleet_config()
    if not (fleet / "skills" / "_lib" / "chief" / "reminders.py").is_file():
        pytest.skip("sibling fleet-config checkout with plan reminders not present")
    _run(tmp_path, "20261203T080000", "success", NOW - timedelta(hours=4))
    _run(tmp_path, "20261203T100000", "failed", NOW - timedelta(hours=2))
    path = _plan(tmp_path, TIMED, AFTER)
    # N = 0: the fallback ring is off, and reminders still fire.
    cfg = SimpleNamespace(chief_fallback_minutes=0, chief_plan_file=str(path), fleet_config_dir=str(fleet))
    check, skips = reminders.ReminderCheck(), SkipLog("fallback", fb.logger)

    for _ in range(2):
        await fb.tick_pass(cfg, fb.Fallback(), skips, check, utc_now=lambda: NOW)

    events = [json.loads(p.read_text(encoding="utf-8")) for p in (tmp_path / "chief-inbox").glob("*.json")]
    by_id = {event["id"]: event for event in events}
    assert len(events) == 2 and set(by_id) == {TIMED["id"], AFTER["id"]}
    assert all(event["kind"] == "reminder" for event in events)
    assert (by_id[AFTER["id"]]["run_id"], by_id[AFTER["id"]]["outcome"]) == ("20261203T100000", "failed")
    assert all(row["fired_at"] for row in read_plan_index(path)["reminders"])

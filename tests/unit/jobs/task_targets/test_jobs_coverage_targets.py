"""Coverage reads what each task actually runs, and notices a silent frequent job.

A registered, enabled entry whose action points at a file that has since moved
exits non-zero on every fire and records nothing. These tests drive
``scan_coverage`` with a faked ``schtasks`` (the bulk ``LIST`` query and the
folder's ``/XML`` dump), so no real Task Scheduler state is read or written.
"""

from __future__ import annotations

import html
import json
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

from src import instance_role
from src.jobs.history import history as jobs_history
from src.jobs.registry.config import Job, Schedule
from src.jobs.schedule import coverage as cov
from src.jobs.schedule import schtasks as jobs_schtasks

NOW = datetime(2026, 8, 1, 12, 0, 0)


@pytest.fixture
def launcher(tmp_path, monkeypatch):
    """A fake install: today's interpreter and entry point exist on disk."""
    app = tmp_path / "app"
    (app / "scripts").mkdir(parents=True)
    python = app / "pythonw.exe"
    script = app / "scripts" / "launcher.py"
    python.write_text("", encoding="utf-8")
    script.write_text("", encoding="utf-8")
    monkeypatch.setattr(jobs_schtasks, "launcher_py", lambda: str(script))
    monkeypatch.setattr(jobs_schtasks, "launcher_python", lambda **k: str(python))
    monkeypatch.setattr(jobs_history, "JOBS_RUNS_DIR", tmp_path / "runs")
    monkeypatch.delenv("LAUNCHER_SESSION_HOST_PORT", raising=False)
    monkeypatch.setenv(instance_role.CANONICAL_OVERRIDE_ENV, "1")
    jobs_schtasks.invalidate_next_run_cache()
    yield SimpleNamespace(
        app=app,
        python=str(python),
        script=str(script),
        # Where the entry point used to be: nothing is there now.
        old_script=str(app / "launcher.py"),
        runs=tmp_path / "runs",
    )
    jobs_schtasks.invalidate_next_run_cache()


def _job(job_id="demo", schedule=None, **kw):
    kw.setdefault("added_at", (NOW - timedelta(hours=1)).isoformat())
    return Job(
        id=job_id,
        name=job_id.title(),
        script_path="C:\\x\\s.py",
        schedule=schedule or Schedule(type="daily", at="09:00"),
        **kw,
    )


def _task_xml(name, command, script, job_id):
    args = html.escape(f'"{script}" run-job {job_id}', quote=False)
    return (
        f"<!-- {name} -->\n"
        '<?xml version="1.0" encoding="UTF-16"?>\n'
        "<Task><Triggers><CalendarTrigger>"
        "<StartBoundary>2026-07-01T09:00:00</StartBoundary>"
        "</CalendarTrigger></Triggers>\n"
        '<Actions Context="Author"><Exec>'
        f"<Command>{html.escape(command, quote=False)}</Command>"
        f"<Arguments>{args}</Arguments>"
        "</Exec></Actions></Task>\n"
    )


def _scheduler(monkeypatch, tasks, *, xml_rc=0):
    """Fake ``schtasks``: ``tasks`` maps task name to ``(command, script, id)``
    registered for it, or ``None`` for an entry the XML dump does not carry."""
    listing = "".join(
        f"TaskName: {name}\nScheduled Task State: Enabled\n"
        "Logon Mode: Interactive/Background\n\n"
        for name in tasks
    )
    xml = "<Tasks>\n" + "".join(
        _task_xml(name, *action) for name, action in tasks.items() if action
    ) + "</Tasks>\n"

    def run(argv):
        if argv[-1] == "/XML":
            return SimpleNamespace(
                returncode=xml_rc,
                stdout="" if xml_rc else xml,
                stderr="ERROR: Access is denied." if xml_rc else "",
            )
        return SimpleNamespace(returncode=0, stdout=listing, stderr="")

    monkeypatch.setattr(jobs_schtasks, "_run_schtasks", run)


def _name(job_id):
    return f"\\AppLauncher\\{job_id}"


@pytest.mark.parametrize("session_less", [False, True], ids=["synced", "session_less"])
def test_a_target_that_no_longer_exists_is_a_problem_naming_it(
    launcher, monkeypatch, session_less
):
    _scheduler(monkeypatch, {
        _name("demo"): (f'"{launcher.python}"', launcher.old_script, "demo"),
    })
    result = cov.scan_coverage([_job(session_less=session_less)], now=NOW)["demo"]
    assert result["state"] == cov.STATE_PROBLEM
    assert launcher.old_script in result["detail"]
    assert _name("demo") in result["detail"]
    assert ("elevated shell" in result["detail"]) is session_less


def test_a_command_other_than_todays_is_stale_even_when_its_files_exist(
    launcher, monkeypatch
):
    other = launcher.app / "launcher.py"
    other.write_text("", encoding="utf-8")
    _scheduler(monkeypatch, {
        _name("demo"): (launcher.python, str(other), "demo"),
    })
    result = cov.scan_coverage([_job()], now=NOW)["demo"]
    assert result["state"] == cov.STATE_PROBLEM
    assert str(other) in result["detail"]


def test_todays_command_spelled_through_another_path_is_ok(launcher, monkeypatch):
    spelled = str(launcher.app / "scripts" / ".." / "scripts" / "launcher.py")
    _scheduler(monkeypatch, {
        _name("demo"): (f'"{launcher.python}"', spelled, "demo"),
    })
    assert cov.scan_coverage([_job()], now=NOW)["demo"]["state"] == cov.STATE_OK


@pytest.mark.parametrize("xml_rc", [1, 0], ids=["query_failed", "task_not_in_dump"])
def test_an_action_that_cannot_be_read_is_unknown(launcher, monkeypatch, xml_rc):
    _scheduler(monkeypatch, {_name("demo"): None}, xml_rc=xml_rc)
    assert cov.scan_coverage([_job()], now=NOW)["demo"]["state"] == cov.STATE_UNKNOWN


def test_another_checkout_cannot_call_a_command_stale(launcher, monkeypatch):
    """A worktree's own paths differ from every real entry; only a file that is
    established gone is a fact there."""
    monkeypatch.setenv(instance_role.CANONICAL_OVERRIDE_ENV, "0")
    other = launcher.app / "launcher.py"
    other.write_text("", encoding="utf-8")
    _scheduler(monkeypatch, {
        _name("here"): (launcher.python, str(other), "here"),
        _name("gone"): (launcher.python, str(launcher.app / "no.py"), "gone"),
    })
    results = cov.scan_coverage([_job("here"), _job("gone")], now=NOW)
    assert results["here"]["state"] == cov.STATE_UNKNOWN
    assert results["gone"]["state"] == cov.STATE_PROBLEM


def test_a_moved_launcher_surfaces_every_task(launcher, monkeypatch):
    jobs = [
        _job("plain"),
        _job("s4u", session_less=True),
        _job("admin", elevated=True),
        _job("twice", Schedule(type="daily_times", at=["09:00", "18:00"])),
    ]
    names = ["plain", "s4u", "admin", "twice-1", "twice-2"]
    _scheduler(monkeypatch, {
        _name(n): (launcher.python, launcher.old_script, n.split("-")[0])
        for n in names
    })
    results = cov.scan_coverage(jobs, now=NOW)
    assert {r["state"] for r in results.values()} == {cov.STATE_PROBLEM}
    for name in names:
        assert _name(name) in results[name.split("-")[0]]["detail"]


# ------------------------------------------------- minutes / hourly silence


def _hourly(**kw):
    kw.setdefault("added_at", "2026-07-01T00:00:00")
    return _job(schedule=Schedule(type="hourly", every=1), **kw)


def _seed(launcher, started, status="success"):
    run_dir = launcher.runs / "demo" / started.strftime("%Y%m%d-%H%M%S")
    run_dir.mkdir(parents=True)
    (run_dir / "run.json").write_text(
        json.dumps({
            "run_id": run_dir.name, "job_id": "demo", "status": status,
            "started_at": started.isoformat(),
        }),
        encoding="utf-8",
    )


def _hourly_result(launcher, monkeypatch, **kw):
    _scheduler(monkeypatch, {
        _name("demo"): (launcher.python, launcher.script, "demo"),
    })
    return cov.scan_coverage([_hourly(**kw)], now=NOW)["demo"]


def test_hourly_job_silent_for_days_is_a_missed_fire(launcher, monkeypatch):
    _seed(launcher, NOW - timedelta(days=5))
    result = _hourly_result(launcher, monkeypatch)
    assert result["state"] == cov.STATE_PROBLEM
    assert result["problems"] == [cov.PROBLEM_MISSED_FIRE]
    assert "2026-07-27T12:00" in result["detail"]


@pytest.mark.parametrize(
    "age, status",
    [(timedelta(hours=2), "success"), (timedelta(days=5), "running")],
    ids=["within_two_intervals", "still_running"],
)
def test_hourly_job_that_is_keeping_up_is_ok(launcher, monkeypatch, age, status):
    _seed(launcher, NOW - age, status)
    assert _hourly_result(launcher, monkeypatch)["state"] == cov.STATE_OK


def test_hourly_job_with_no_record_at_all_is_unknown(launcher, monkeypatch):
    assert _hourly_result(launcher, monkeypatch)["state"] == cov.STATE_UNKNOWN


def test_hourly_job_added_a_moment_ago_expects_nothing_yet(launcher, monkeypatch):
    added = (NOW - timedelta(minutes=30)).isoformat()
    result = _hourly_result(launcher, monkeypatch, added_at=added)
    assert result["state"] == cov.STATE_OK

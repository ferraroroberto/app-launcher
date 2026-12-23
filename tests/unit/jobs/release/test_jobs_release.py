"""A queued or chained run starts in its own Job's Windows session.

A detached child inherits the releasing executor's session, so a release
across session kinds goes through the Job's registered task and the executor
that task starts adopts the waiting run. Nothing here starts a real task.
"""

from __future__ import annotations

import subprocess
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

from app.cli.commands import run_job_cmd as rjc
from src.app_config import AppConfig
from src.desktop import session_kind
from src.jobs.history import history
from src.jobs.history.history import read_run, runs_dir, write_run_json
from src.jobs.registry.config import Job, JobsConfig, Schedule
from src.jobs.run import queue, reap, release
from src.jobs.run.run_status import RunStatus
from src.jobs.schedule.schtasks import SCHTASKS_TIMEOUT_RC, start_task

RUN_ID = "20260101T000010"
DAILY = Schedule(type="daily", at="03:00")
TASK = "\\AppLauncher\\backup"


@pytest.fixture
def box(tmp_path, monkeypatch):
    """A fake box: which session we are in, what the task answers, what was started."""
    script = tmp_path / "ok.py"
    script.write_text("import sys; sys.exit(0)\n", encoding="utf-8")
    state = SimpleNamespace(
        session=1, answer=(True, ""), logged_on=True, spawned=[], tasks=[],
        script=str(script), jobs=[],
    )
    runs = tmp_path / "runs"
    runs.mkdir()
    monkeypatch.setattr(history, "JOBS_RUNS_DIR", runs)
    monkeypatch.setattr(queue, "JOBS_QUEUE_PATH", runs / "_queue.json")
    monkeypatch.setattr(release, "current_session_id", lambda: state.session)
    monkeypatch.setattr(release, "_user_is_logged_on", lambda: state.logged_on)
    monkeypatch.setattr(
        release.schtasks, "start_task", lambda name: state.tasks.append(name) or state.answer
    )
    monkeypatch.setattr(
        queue, "spawn_run_job_detached", lambda *a: state.spawned.append(a) or 1234
    )
    for module in (release, rjc):
        monkeypatch.setattr(module, "load_jobs", lambda: JobsConfig(jobs=list(state.jobs)))
    monkeypatch.setattr(
        rjc, "load_webapp_config",
        lambda: SimpleNamespace(
            notify_on_failure=False, notify_failure_summary=False, notify_failure_streak=0,
        ),
    )
    return state


def add_job(box, job_id="backup", **fields) -> Job:
    job = Job(id=job_id, name=job_id, script_path=box.script, **fields)
    box.jobs.append(job)
    return job


def enqueue(job, *, trigger="scheduled", params=None):
    """A run that has been sitting in its group's queue for an hour."""
    write_run_json(
        runs_dir(job.id) / RUN_ID, run_id=RUN_ID, job_id=job.id, trigger=trigger,
        params=params, status=RunStatus.QUEUED,
        started_at=(datetime.now() - timedelta(hours=1)).isoformat(timespec="seconds"),
    )
    queue.enqueue_mutex(
        "heavy", {"job_id": job.id, "run_id": RUN_ID, "trigger": trigger, "params": params}
    )


def record(job):
    return read_run(runs_dir(job.id) / RUN_ID)


def execute(job, **args):
    base = {"job_id": job.id, "trigger": "scheduled", "run_id": None, "params": None}
    return rjc.RunJobCommand(AppConfig()).execute(SimpleNamespace(**{**base, **args}))


@pytest.mark.parametrize(
    "session_less, session", [(True, 1), (False, 0)],
    ids=["session-less from the desktop", "desktop from session 0"],
)
def test_a_release_across_session_kinds_goes_through_the_jobs_own_task(box, session_less, session):
    box.session = session
    job = add_job(box, session_less=session_less, schedule=DAILY)
    enqueue(job)
    queue.drain_mutex_queue("heavy")
    assert (box.tasks, box.spawned) == ([TASK], [])
    # It waits for its executor, and its queue time is not counted as a hang.
    assert reap.finalize_dead_runs(job) == []
    assert record(job)["status"] == RunStatus.PENDING


@pytest.mark.parametrize("session_less, session", [(True, 0), (False, 1), (True, None)])
def test_a_release_in_the_right_or_an_unknown_session_spawns_directly(box, session_less, session):
    box.session = session
    job = add_job(box, session_less=session_less, schedule=DAILY)
    enqueue(job)
    queue.drain_mutex_queue("heavy")
    assert (box.tasks, box.spawned) == ([], [(job.id, RUN_ID, "scheduled", None)])


def test_the_executor_the_task_starts_runs_the_waiting_run_once(box):
    job = add_job(box, session_less=True, schedule=DAILY)
    enqueue(job, trigger="chain:up")
    queue.drain_mutex_queue("heavy")

    box.session = 0
    assert execute(job) == 0
    got = record(job)
    assert (got["status"], got["trigger"], got["session_id"]) == (RunStatus.SUCCESS, "chain:up", 0)
    assert "session_note" not in got
    # The next genuine trigger is a run of its own.
    assert execute(job) == 0
    assert len(list(runs_dir(job.id).glob("*/run.json"))) == 2


def test_the_handed_off_run_keeps_its_parameters(box):
    job = add_job(box, session_less=True, schedule=DAILY)
    enqueue(job, trigger="manual", params={"depth": "2"})
    queue.drain_mutex_queue("heavy")
    args = SimpleNamespace(trigger="scheduled", run_id=None, params=None)
    rjc._adopt_handed_off_run(job, args)
    assert vars(args) == {"trigger": "manual", "run_id": RUN_ID, "params": '{"depth": "2"}'}


def test_a_chained_run_goes_through_its_own_task(box):
    job = add_job(box, session_less=True, schedule=DAILY)
    queue.dispatch_chain_run(box.jobs, job, "up")
    assert (box.tasks, box.spawned) == ([TASK], [])


def test_a_manual_fire_stays_in_the_session_it_was_asked_from(box):
    job = add_job(box, session_less=True, schedule=DAILY)
    queue.admit_and_spawn(box.jobs, job, "manual")
    assert box.tasks == []
    assert len(box.spawned) == 1


def _no_task(box):
    box.jobs[0].schedule = Schedule(type="none")


def _refused(box):
    box.answer = (False, "access denied")


def _busy(box):
    other = "20260101T000020"
    write_run_json(
        runs_dir(box.jobs[0].id) / other, run_id=other, status=RunStatus.RUNNING,
        started_at=datetime.now().isoformat(),
    )


@pytest.mark.parametrize(
    "arrange, why",
    [(_no_task, "no scheduled task"), (_refused, "access denied"), (_busy, "is active")],
)
def test_a_run_that_cannot_be_handed_off_runs_here_and_says_why(box, arrange, why):
    job = add_job(box, session_less=True, schedule=DAILY)
    enqueue(job)
    arrange(box)
    queue.drain_mutex_queue("heavy")
    assert box.spawned == [(job.id, RUN_ID, "scheduled", None)]

    execute(job, run_id=RUN_ID)
    got = record(job)
    assert got["session_id"] == 1
    assert why in got["session_note"]


def test_a_desktop_run_released_while_nobody_is_logged_on_runs_here_and_says_why(box):
    box.session, box.logged_on = 0, False
    job = add_job(box, schedule=DAILY)
    enqueue(job)
    queue.drain_mutex_queue("heavy")
    assert box.tasks == []
    execute(job, run_id=RUN_ID)
    assert "no logged-on desktop session" in record(job)["session_note"]


def test_an_unconfirmed_start_is_not_spawned_a_second_time(box):
    box.answer = (None, "timed out")
    job = add_job(box, session_less=True, schedule=DAILY)
    enqueue(job)
    queue.drain_mutex_queue("heavy")
    assert box.spawned == []
    assert record(job)["status"] == RunStatus.PENDING


def test_a_run_the_reaper_failed_is_not_adopted(box):
    job = add_job(box, session_less=True, schedule=DAILY)
    enqueue(job)
    queue.drain_mutex_queue("heavy")
    write_run_json(runs_dir(job.id) / RUN_ID, status=RunStatus.FAILED)
    assert release.adopt_handed_off_run(job) is None


@pytest.mark.parametrize("session, stamped", [(0, 0), (3, 3), (None, release.UNKNOWN_SESSION)])
def test_every_run_record_carries_its_session(box, session, stamped):
    box.session = session
    ran = add_job(box)
    execute(ran, trigger="manual", run_id=RUN_ID)
    broken = add_job(box, "broken")
    broken.script_path = box.script + ".missing"
    execute(broken, trigger="manual", run_id=RUN_ID)
    skipped = add_job(box, "skipped", cooldown_seconds=3600)
    execute(skipped, trigger="manual", run_id="20260101T000000")
    execute(skipped, run_id=RUN_ID)
    assert record(skipped)["status"] == RunStatus.SKIPPED
    assert [record(j).get("session_id") for j in (ran, broken, skipped)] == [stamped] * 3


@pytest.mark.parametrize(
    "rc, stderr, expected",
    [
        (0, "", (True, "")),
        (1, "denied\n", (False, "denied")),
        (1, "", (False, "schtasks rc=1")),
        (SCHTASKS_TIMEOUT_RC, "late", (None, "late")),
    ],
)
def test_a_task_start_reports_accepted_refused_and_unconfirmed(rc, stderr, expected):
    calls = []

    def runner(argv):
        calls.append(argv)
        return subprocess.CompletedProcess(argv, rc, stdout="", stderr=stderr)

    assert start_task(TASK, runner=runner) == expected
    assert calls == [["schtasks", "/Run", "/TN", TASK]]


def test_the_session_id_is_none_where_it_cannot_be_read(monkeypatch):
    monkeypatch.setattr(session_kind.sys, "platform", "linux")
    assert session_kind.current_session_id() is None
    monkeypatch.setattr(session_kind.sys, "platform", "win32")

    def refuse():
        raise OSError("no session")

    monkeypatch.setattr(session_kind, "_own_session_id", refuse)
    assert session_kind.current_session_id() is None


@pytest.mark.parametrize("users, expected", [(["SomeOne"], True), (["other"], False), ([], False)])
def test_the_account_is_logged_on_when_a_session_names_it(monkeypatch, users, expected):
    fake = SimpleNamespace(
        Process=lambda: SimpleNamespace(username=lambda: "BOX\\someone"),
        users=lambda: [SimpleNamespace(name=u) for u in users],
        Error=release.psutil.Error,
    )
    monkeypatch.setattr(release, "psutil", fake)
    assert release._user_is_logged_on() is expected

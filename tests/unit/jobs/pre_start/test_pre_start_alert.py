"""A Job that fails before its child process exists alerts, once per failure streak,
and is followed up like any failed run: its ``on_failure`` chain and its mutex group.

No Job runs here: the child spawn is a stand-in, the mailbox, run history and
registry live in ``tmp_path``, and the owner's channels are recorded lists.
"""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from app.cli.commands import run_job_cmd as rjc
from app.webapp.routers.jobs import jobs_run
from src import instance_role, notifications, webapp_config
from src import jobs as jobs_mod
from src.app_config import AppConfig
from src.chief.events import job_failed
from src.jobs.history import history
from src.jobs.registry.config import Job, JobsConfig, save_jobs
from src.jobs.run import queue, reap
from src.webapp_config import WebappConfig


@pytest.fixture
def world(isolated_jobs, tmp_path, monkeypatch):
    """A canonical instance with a live chief, all of it in ``tmp_path``."""
    cfg = WebappConfig(
        chief_job_failures=True,
        chief_inbox_dir=str(tmp_path / "chief-inbox"),
        sessions_state_file=str(tmp_path / "sessions-state.json"),
        notify_on_failure=True,
    )
    for module in (rjc, reap, webapp_config):
        monkeypatch.setattr(module, "load_webapp_config", lambda: cfg)
    monkeypatch.setattr(instance_role, "canonical_instance", lambda *a, **k: (True, "canonical"))
    state = SimpleNamespace(cfg=cfg, tmp=tmp_path, chief=True, pushes=[], pushover=[], clock=0,
                            extra={}, others=[], spawned=[], unspawnable=set())
    monkeypatch.setattr(job_failed, "chief_live", lambda *a: state.chief)
    monkeypatch.setattr(notifications.web_push, "notify", lambda *a, **k: state.pushes.append(a))
    monkeypatch.setattr(notifications, "build_notifier_from_config", lambda _cfg: SimpleNamespace(
        notify=lambda title, body, severity: state.pushover.append((title, body))))

    def no_child(*a, **k):
        raise AssertionError("a test must not start a process")

    monkeypatch.setattr(rjc.subprocess, "Popen", no_child)

    def spawn(job_id, *a, **k):
        if job_id in state.unspawnable:
            raise OSError("CreateProcess failed")
        state.spawned.append(job_id)

    monkeypatch.setattr(queue, "spawn_run_job_detached", spawn)

    def tick() -> str:
        state.clock += 1
        return f"20260101T{state.clock:06d}"

    for module in (rjc, queue):
        monkeypatch.setattr(module, "new_run_id", tick)
    return state


def _job(world, **over) -> Job:
    script = world.tmp / "present.py"
    script.write_text("raise SystemExit('never run')\n", encoding="utf-8")
    job = Job(**{"id": "broken", "name": "Broken", "script_path": str(script), **{**world.extra, **over}})
    save_jobs(JobsConfig(jobs=[job, *world.others]))
    return job


def _fire(**over) -> int:
    args = {"job_id": "broken", "trigger": "scheduled", "run_id": None, "params": None, "dry_run": False}
    return rjc.RunJobCommand(AppConfig()).execute(SimpleNamespace(**{**args, **over}))


def _events(world):
    return [json.loads(p.read_text(encoding="utf-8"))
            for p in sorted((world.tmp / "chief-inbox").glob("*.json"))]


def _raises(exc):
    def boom(*a, **k):
        raise exc
    return boom


def _missing_script(world, monkeypatch):
    _job(world, script_path=str(world.tmp / "gone.py"))
    _fire()


def _missing_secret(world, monkeypatch):
    _job(world, env={"TOKEN": "$secret:not-there"})
    _fire()


def _bad_command(world, monkeypatch):
    _job(world)
    monkeypatch.setattr(rjc.subprocess, "Popen", _raises(ValueError("embedded null character")))
    _fire()


def _bad_params(world, monkeypatch):
    _job(world)
    _fire(params="{not json")


def _spawn_error(world, monkeypatch):
    _job(world)
    monkeypatch.setattr(rjc.subprocess, "Popen", _raises(FileNotFoundError("no interpreter")))
    _fire()


def _launcher_spawn_error(world, monkeypatch):
    job = _job(world)
    world.unspawnable.add("broken")
    assert queue.admit_and_spawn([job], job, "webhook")["status"] == "failed"


def _dry_run_spawn_error(world, monkeypatch):
    job = _job(world)
    monkeypatch.setattr(jobs_mod, "spawn_run_job_detached", _raises(OSError("CreateProcess failed")))
    with pytest.raises(HTTPException):
        asyncio.run(jobs_run._dry_run_execute(job, {}))


def _enqueue(job_id):
    run_dir = history.new_run_dir(job_id, queue.new_run_id())
    history.write_run_json(run_dir, run_id=run_dir.name, status="queued", trigger="scheduled")
    queue.enqueue_mutex("g", {"job_id": job_id, "run_id": run_dir.name, "trigger": "scheduled"})


def _queued_then_unspawnable(world, monkeypatch):
    _job(world, **{"mutex_group": "g", **world.extra})
    world.unspawnable.add("broken")
    behind = queue.pop_mutex_entry("g")
    _enqueue("broken")
    if behind:
        queue.enqueue_mutex("g", behind)
    queue.drain_mutex_queue("g")


def _never_picked_up(world, monkeypatch):
    job = _job(world)
    run_dir = history.new_run_dir("broken", queue.new_run_id())
    started = datetime.now() - timedelta(seconds=reap._PENDING_NO_PID_GRACE_SECONDS + 5)
    history.write_run_json(run_dir, run_id=run_dir.name, status="pending",
                           started_at=started.isoformat(timespec="seconds"))
    assert len(reap.reap_stranded_runs(job)) == 1


CASES = [
    (_missing_script, "script-missing"),
    (_missing_secret, "env-missing"),
    (_bad_command, "bad-command"),
    (_bad_params, "bad-command"),
    (_spawn_error, "spawn-error"),
    (_launcher_spawn_error, "spawn-error"),
    (_dry_run_spawn_error, "spawn-error"),
    (_queued_then_unspawnable, "spawn-error"),
    (_never_picked_up, "spawn-error"),
]


@pytest.mark.parametrize("fail,reason", CASES)
def test_each_pre_start_failure_is_one_event_and_one_notification(world, monkeypatch, fail, reason):
    fail(world, monkeypatch)

    (event,) = _events(world)
    assert (event["kind"], event["job_id"], event["exit_code"], event["outcome"]) == (
        "job-failed", "broken", None, reason)
    (push,) = world.pushes
    (pushover,) = world.pushover
    for text in (push[3], pushover[1]):
        assert "exit=-" in text and f"did not start: {reason}" in text
    record = history.latest_run("broken")
    assert (record["status"], record["pre_start_failure"]) == ("failed", reason)


@pytest.mark.parametrize("fail,reason", CASES)
def test_a_repeat_in_the_same_streak_alerts_nobody_again(world, monkeypatch, caplog, fail, reason):
    caplog.set_level("INFO", logger=job_failed.logger.name)
    for _ in range(3):
        fail(world, monkeypatch)

    assert len(history.list_runs("broken")) == 3
    assert (len(_events(world)), len(world.pushes), len(world.pushover)) == (1, 1, 1)
    repeats = [r for r in caplog.messages if "already told in this streak" in r]
    assert len(repeats) == 2 and all("skipped" in line for line in repeats)


def test_the_streak_stays_quiet_after_its_first_run_is_pruned(world, monkeypatch):
    for _ in range(history.MAX_RUNS_PER_JOB + 3):
        _missing_script(world, monkeypatch)
    assert len(history.list_runs("broken")) == history.MAX_RUNS_PER_JOB
    assert (len(_events(world)), len(world.pushes)) == (1, 1)


def test_a_run_that_started_ends_the_streak(world, monkeypatch):
    _missing_script(world, monkeypatch)
    started = history.new_run_dir("broken", queue.new_run_id())
    history.write_run_json(started, run_id=started.name, status="success", exit_code=0)
    _missing_script(world, monkeypatch)
    assert (len(_events(world)), len(world.pushes)) == (2, 2)


def test_a_chief_that_starts_later_still_hears_of_the_streak(world, monkeypatch):
    world.chief = False
    _missing_script(world, monkeypatch)
    assert _events(world) == [] and len(world.pushes) == 1
    world.chief = True
    _missing_script(world, monkeypatch)
    _missing_script(world, monkeypatch)
    assert (len(_events(world)), len(world.pushes)) == (1, 1)


def test_the_configured_failure_count_alert_survives_the_dedupe(world, monkeypatch):
    world.cfg.notify_failure_streak = 3
    for _ in range(4):
        _missing_script(world, monkeypatch)
    assert [title for title, _ in world.pushover] == ["❌ Broken", "🔁 Broken — 3 consecutive failures"]


def test_a_queued_run_of_a_removed_job_does_not_stay_queued(world, monkeypatch):
    save_jobs(JobsConfig(jobs=[]))
    run_dir = history.new_run_dir("broken", queue.new_run_id())
    history.write_run_json(run_dir, run_id=run_dir.name, status="queued")
    queue.enqueue_mutex("g", {"job_id": "broken", "run_id": run_dir.name, "trigger": "scheduled"})
    queue.drain_mutex_queue("g", spawn=_raises(OSError("CreateProcess failed")))
    assert history.read_run(run_dir)["status"] == "failed"
    assert _events(world) == []


def _other(world, job_id, **over) -> Job:
    job = Job(id=job_id, name=job_id, script_path=str(world.tmp / "present.py"), **over)
    world.others.append(job)
    return job


@pytest.mark.parametrize("fail,reason", CASES)
def test_each_pre_start_failure_fires_the_on_failure_chain(world, monkeypatch, fail, reason):
    _other(world, "rescue")
    world.extra = {"on_failure": ["rescue"]}
    for count in (1, 2):  # once per failure, not once per streak
        fail(world, monkeypatch)
        rescues = history.list_runs("rescue")
        assert [r["chained_from"] for r in rescues] == ["broken"] * count
        assert world.spawned == ["rescue"] * count


@pytest.mark.parametrize("fail,reason", CASES)
def test_each_pre_start_failure_releases_its_group(world, monkeypatch, fail, reason):
    _other(world, "sibling", mutex_group="g")
    world.extra = {"mutex_group": "g"}
    _enqueue("sibling")
    fail(world, monkeypatch)
    assert world.spawned == ["sibling"]
    assert queue.peek_mutex_queue("g") == []


def test_a_failed_start_releases_only_one_run(world, monkeypatch):
    """The released run reads ``queued`` until its executor starts, and still holds the group."""
    for job_id in ("first", "second"):
        _other(world, job_id, mutex_group="g")
        _enqueue(job_id)
    world.extra = {"mutex_group": "g"}
    _missing_script(world, monkeypatch)
    _missing_script(world, monkeypatch)
    assert world.spawned == ["first"]
    assert [e["job_id"] for e in queue.peek_mutex_queue("g")] == ["second"]


def test_a_chained_job_in_the_same_group_goes_before_the_queue(world, monkeypatch):
    for job_id in ("rescue", "sibling"):
        _other(world, job_id, mutex_group="g")
    _enqueue("sibling")
    world.extra = {"mutex_group": "g", "on_failure": ["rescue"]}
    _missing_script(world, monkeypatch)
    assert world.spawned == ["rescue"]
    assert [e["job_id"] for e in queue.peek_mutex_queue("g")] == ["sibling"]


def test_a_failed_start_waits_for_the_same_jobs_live_run(world, monkeypatch):
    """A second fire can fail to start while the job's older run still holds the group."""
    _other(world, "sibling", mutex_group="g")
    _enqueue("sibling")
    live = history.new_run_dir("broken", queue.new_run_id())
    history.write_run_json(live, run_id=live.name, status="running", pid=4242)
    monkeypatch.setattr(reap, "is_pid_alive", lambda *a: True)
    world.extra = {"mutex_group": "g"}
    _missing_script(world, monkeypatch)
    assert world.spawned == [] and len(queue.peek_mutex_queue("g")) == 1


def test_a_run_reaped_during_an_admission_fires_its_chain_at_the_next_sweep(world):
    _other(world, "rescue")
    job = _job(world, on_failure=["rescue"])
    run_dir = history.new_run_dir("broken", queue.new_run_id())
    started = datetime.now() - timedelta(seconds=reap._PENDING_NO_PID_GRACE_SECONDS + 5)
    history.write_run_json(run_dir, run_id=run_dir.name, status="pending",
                           started_at=started.isoformat(timespec="seconds"))
    assert len(reap.finalize_dead_runs(job)) == 1
    assert world.spawned == []
    for _ in range(2):
        reap.reap_stranded_runs(job)
    assert world.spawned == ["rescue"]

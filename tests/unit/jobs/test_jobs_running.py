"""``GET /api/jobs/running``: which processes are Jobs right now."""

from __future__ import annotations

import os

import psutil
import pytest

from src.jobs.history import history as jobs_history
from src.jobs.run.run_status import RunStatus
from src.jobs.run.running import running_job_roots


@pytest.fixture(autouse=True)
def runs_root(tmp_path, monkeypatch):
    monkeypatch.setattr(jobs_history, "JOBS_RUNS_DIR", tmp_path)


def _start_run(job_id: str, create_time_offset: float = 0.0):
    """A running record whose root is this test process."""
    run_dir = jobs_history.new_run_dir(job_id)
    jobs_history.write_run_json(
        run_dir,
        job_id=job_id,
        run_id=run_dir.name,
        status=RunStatus.RUNNING,
        pid=os.getpid(),
        pid_create_time=psutil.Process().create_time() + create_time_offset,
    )
    return run_dir


def test_running_run_is_listed_and_drops_out_when_finished():
    run_dir = _start_run("scan")

    assert running_job_roots() == {
        "jobs": [{
            "job_id": "scan",
            "run_id": run_dir.name,
            "pid": os.getpid(),
            "pid_create_time": psutil.Process().create_time(),
        }],
        "unconfirmed": 0,
    }

    jobs_history.write_run_json(run_dir, status=RunStatus.SUCCESS, exit_code=0)

    assert running_job_roots() == {"jobs": [], "unconfirmed": 0}


def test_reused_pid_is_not_reported():
    _start_run("scan", create_time_offset=-3600.0)

    assert running_job_roots() == {"jobs": [], "unconfirmed": 0}


def test_unreadable_process_is_unconfirmed_not_listed(monkeypatch):
    _start_run("scan")

    def _denied(pid):
        raise psutil.AccessDenied(pid)

    monkeypatch.setattr(psutil, "Process", _denied)

    assert running_job_roots() == {"jobs": [], "unconfirmed": 1}


def test_route_serves_the_list(webapp_client):
    client, _app, _overrides = webapp_client

    response = client.get("/api/jobs/running")

    assert response.status_code == 200
    assert set(response.json()) == {"jobs", "unconfirmed"}

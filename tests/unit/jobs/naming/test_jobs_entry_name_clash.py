"""No create or edit may give two Jobs the same Task Scheduler entry name.

A ``daily_times`` Job registers ``<id>-1``, ``<id>-2``, … and a duplicate Job
name is suffixed the same way, so ``schtasks /Create /F`` would silently
overwrite the other Job's entry. The scheduler is a recorder here.
"""

from __future__ import annotations

import subprocess

import pytest

from src.jobs.registry.config import load_jobs
from src.jobs.schedule import schtasks

_TWICE = {"type": "daily_times", "at": ["06:00", "18:00"]}
_DAILY = {"type": "daily", "at": "07:00"}


@pytest.fixture
def box(webapp_client, tmp_path, monkeypatch):
    """``(client, created)``: the webapp, and every entry name it registered."""
    created: list = []

    def record(argv):
        if argv[:2] == ["schtasks", "/Create"]:
            created.append(argv[argv.index("/TN") + 1].rsplit("\\", 1)[-1])
        return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")

    monkeypatch.setattr(schtasks, "_run_schtasks", record)
    script = tmp_path / "s.py"
    script.write_text("print('ok')\n", encoding="utf-8")
    client = webapp_client[0]

    def create(name, schedule, **extra):
        body = {"name": name, "schedule": schedule, "script_path": str(script),
                "acknowledge_warnings": True, **extra}
        return client.post("/api/jobs", json=body)

    client.create = create
    return client, created


def test_duplicate_name_skips_a_daily_times_slot(box):
    client, created = box
    client.create("Demo", _TWICE)
    assert client.create("Demo", _DAILY).json()["job"]["id"] == "demo-3"
    assert created == ["demo-1", "demo-2", "demo-3"]


def test_new_daily_times_job_skips_slots_that_are_another_jobs_id(box):
    client, created = box
    client.create("Demo 2", _DAILY)
    assert client.create("Demo", _TWICE).json()["job"]["id"] == "demo-3"
    assert created == ["demo-2", "demo-3-1", "demo-3-2"]


def test_a_chosen_id_that_is_a_slot_name_is_refused(box):
    client, created = box
    client.create("Demo", _TWICE)
    response = client.create("Nightly", _DAILY, id="demo-2")
    assert response.status_code == 409
    assert "'Demo' (id demo)" in response.json()["detail"]
    assert created == ["demo-1", "demo-2"]


def test_edit_that_would_take_another_jobs_name_is_refused(box):
    client, created = box
    client.create("Demo", _DAILY)
    client.create("Demo 2", {"type": "none"})  # no entry, but a save of it deletes `demo-2`
    response = client.put(
        "/api/jobs/demo", json={"schedule": _TWICE, "acknowledge_warnings": True}
    )
    assert response.status_code == 400
    assert "'Demo 2' (id demo-2)" in response.json()["detail"]
    assert created == ["demo"]
    assert {j.id: j.schedule.type for j in load_jobs().jobs} == {"demo": "daily", "demo-2": "none"}


def test_a_paused_job_keeps_its_slot_names_for_resume(box):
    client, created = box
    client.create("Demo", _TWICE)
    client.post("/api/jobs/demo/pause")
    assert client.create("Demo", _DAILY).json()["job"]["id"] == "demo-3"
    client.post("/api/jobs/demo/resume")
    assert created == ["demo-1", "demo-2", "demo-3", "demo-1", "demo-2"]

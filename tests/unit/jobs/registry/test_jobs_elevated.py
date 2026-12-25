"""`elevated` job flag and what a save may do to its Task Scheduler entry.

An elevated job's real entry needs ``/RL HIGHEST``, which only an
already-elevated caller can create — this webapp process never is. So
`sync_schtasks()` creates nothing for it, and removes only an entry that
cannot be the hand-registered one.
"""

from __future__ import annotations

import subprocess
from typing import List

import pytest

from src import jobs as jobs_mod
from src.jobs.registry import config as jc
from src.jobs.registry.config import (
    Job,
    JobsConfig,
    Schedule,
    job_from_dict,
    save_jobs,
    update_job,
)


def _mk_completed(stdout: str = "", rc: int = 0) -> subprocess.CompletedProcess:
    return subprocess.CompletedProcess(args=[], returncode=rc, stdout=stdout, stderr="")


class TestElevatedRoundTrip:
    def test_default_is_false_and_omitted(self):
        job = Job(id="j", name="J", script_path="C:\\x\\s.py")
        assert job.elevated is False
        assert "elevated" not in job.to_dict()

    def test_true_emitted_and_parsed(self):
        job = Job(id="j", name="J", script_path="C:\\x\\s.py", elevated=True)
        payload = job.to_dict()
        assert payload["elevated"] is True
        assert job_from_dict(payload).elevated is True

    def test_from_dict_defaults_false(self):
        job = job_from_dict(
            {"id": "j", "name": "J", "script_path": "C:\\x\\s.py"}
        )
        assert job.elevated is False

    def test_update_job_toggles(self, tmp_path, monkeypatch):
        monkeypatch.setattr(jc, "DEFAULT_JOBS_PATH", tmp_path / "jobs.json")
        cfg = JobsConfig(jobs=[Job(id="j", name="J", script_path="C:\\x\\s.py")])
        save_jobs(cfg)
        update_job(cfg, "j", elevated=True)
        assert jc.get_by_id(cfg, "j").elevated is True
        update_job(cfg, "j", elevated=False)
        assert jc.get_by_id(cfg, "j").elevated is False


_ENTRY = "\\AppLauncher\\hwinfo"


def _scheduler(run_level: str, calls: List[List[str]], xml_rc: int = 0):
    """One registered entry for ``hwinfo``, its XML carrying ``run_level``."""
    xml = f"<!-- {_ENTRY} -->\n<Task><Principals>{run_level}</Principals></Task>\n"

    def runner(argv):
        calls.append(argv)
        if argv[:2] == ["schtasks", "/Query"]:
            if "/XML" in argv:
                return _mk_completed(stdout=xml, rc=xml_rc)
            return _mk_completed(stdout=f'"{_ENTRY}","ready","..."\n')
        return _mk_completed()

    return runner


class TestSyncSchtasksSkipsElevated:
    """Delete needs no elevation, recreate does: any save of an elevated job
    that removed its entry left it silently unscheduled."""

    _HIGHEST = "<RunLevel>HighestAvailable</RunLevel>"

    @pytest.mark.parametrize(
        ("schedule", "run_level", "xml_rc", "deleted"),
        [
            (Schedule(type="hourly", every=8), _HIGHEST, 0, False),
            # Not established as un-elevated, so not removed.
            (Schedule(type="hourly", every=8), _HIGHEST, 1, False),
            # Left over from before the job was elevated: it would keep firing.
            (Schedule(type="hourly", every=8), "", 0, True),
            # No schedule any more: nothing has to be recreated.
            (Schedule(type="none"), _HIGHEST, 0, True),
        ],
        ids=["hand-registered", "unreadable", "stale-unelevated", "unscheduled"],
    )
    def test_save_keeps_the_hand_registered_entry(self, schedule, run_level, xml_rc, deleted):
        job = Job(
            id="hwinfo",
            name="HWiNFO restart",
            script_path="C:\\stub\\hwinfo_restart.py",
            schedule=schedule,
            elevated=True,
        )
        calls: List[List[str]] = []

        created = jobs_mod.sync_schtasks(job, runner=_scheduler(run_level, calls, xml_rc))

        assert created == []
        assert any(c[:2] == ["schtasks", "/Delete"] for c in calls) is deleted
        assert not any(c[:2] == ["schtasks", "/Create"] for c in calls)

    def test_default_job_still_syncs_normally(self):
        job = Job(
            id="plain",
            name="Plain",
            script_path="C:\\stub\\demo.py",
            schedule=Schedule(type="daily", at="06:00"),
        )
        calls: List[List[str]] = []

        def runner(argv):
            calls.append(argv)
            if argv[:2] == ["schtasks", "/Query"]:
                return _mk_completed(stdout="", rc=0)
            return _mk_completed(rc=0)

        created = jobs_mod.sync_schtasks(job, runner=runner)
        assert created == ["\\AppLauncher\\plain"]
        assert any(c[:2] == ["schtasks", "/Create"] for c in calls)

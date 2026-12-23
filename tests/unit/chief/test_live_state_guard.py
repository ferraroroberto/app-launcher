"""No test writes the live fleet state a running chief reads (``tests/_live_state_guard.py``).

Safe to run without the guard: each case raises the audit event alone, records a
writer's destination, or points at a temp stand-in, so a red run writes nothing
live.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from src import chief_session_end, instance_role
from src.chief.events import job_failed
from src.jobs.registry.config import Job
from src.jobs.run import reap
from src.subprocess_flags import NO_WINDOW
from src.webapp_config import WEBAPP_CONFIG_PATH_ENV, WebappConfig
from tests._credential_hygiene import HOST_STATE_KEYS


def _announce_write(path: Path) -> None:
    """Raise the event ``open(path, "w")`` raises, without opening anything."""
    sys.audit("open", str(path), "w", os.O_WRONLY | os.O_CREAT | os.O_TRUNC)


@pytest.mark.parametrize("key", ["chief_plan_file", "chief_managed_file"])
def test_a_write_to_a_live_chief_file_is_refused(key):
    live = Path(getattr(WebappConfig(), key))
    for spelling in (live, Path(os.path.realpath(live))):  # the app's writers resolve first
        with pytest.raises(PermissionError):
            _announce_write(spelling)
    with pytest.raises(PermissionError):
        sys.audit("os.rename", "plan.tmp", str(live), -1, -1)
    sys.audit("open", str(live), "r", os.O_RDONLY)  # reading stays allowed


def test_the_mailbox_a_reaped_run_publishes_to_refuses_writes(isolated_jobs, monkeypatch):
    # Everything a primary checkout with a live chief supplies to the reap path,
    # with the config resolving to the real mailbox.
    monkeypatch.setattr(instance_role, "canonical_instance", lambda *a, **k: (True, "canonical"))
    monkeypatch.setattr(job_failed, "chief_live", lambda *a: True)
    monkeypatch.setattr(reap, "load_webapp_config", WebappConfig)
    monkeypatch.setattr(reap, "is_pid_alive", lambda *a, **k: False)
    destinations = []
    monkeypatch.setattr(chief_session_end, "runtime_files", SimpleNamespace(
        make_dirs=lambda path: destinations.append(Path(path)),
        save_text=lambda *a, **k: None,
        replace=lambda *a, **k: None,
    ))
    run_dir = isolated_jobs / "solo" / "20260101T000000"
    run_dir.mkdir(parents=True)
    (run_dir / "run.json").write_text(
        json.dumps({
            "run_id": run_dir.name, "job_id": "solo", "status": "running",
            "pid": 4242, "started_at": "2026-01-01T00:00:00",
        }),
        encoding="utf-8",
    )

    reap.finalize_dead_runs(Job(id="solo", name="Solo", script_path="C:/nowhere/x.py"))

    assert destinations, "nothing was published, so this proves nothing"
    with pytest.raises(PermissionError):
        _announce_write(destinations[0] / "event.json")


def test_an_outer_config_override_never_reaches_a_test(tmp_path, project_root):
    # The one test that leaves an unreadable plan behind, run with an override
    # naming a stand-in plan: the stand-in must come through untouched.
    outer = {key: str(tmp_path / relative) for key, relative in HOST_STATE_KEYS.items()}
    plan = Path(outer["chief_plan_file"])
    plan.parent.mkdir(parents=True)
    plan.write_text("{}", encoding="utf-8")
    config = tmp_path / "outer.json"
    config.write_text(json.dumps(outer), encoding="utf-8")
    env = {**os.environ, WEBAPP_CONFIG_PATH_ENV: str(config)}
    env.pop("LAUNCHER_VERIFY_PROGRESS_LOG", None)

    done = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider",
         "tests/unit/chief/test_chief_question_keys.py::test_sessions_poll_says_unknown_for_an_unreadable_plan"],
        cwd=project_root, env=env, capture_output=True, text=True, errors="replace",
        timeout=90, creationflags=NO_WINDOW,
    )

    assert done.returncode == 0, done.stdout
    assert plan.read_text(encoding="utf-8") == "{}", "a test wrote the outer config's plan file"

"""A Job's chief event, published or skipped, leaves a line that outlives the run.

Task Scheduler starts the executor under ``pythonw``, which has no console, and
an acked mailbox event is deleted: without this line nothing on disk says the
event ever existed.
"""

from __future__ import annotations

import json
import logging
import sys
from types import SimpleNamespace

import pytest

from app.cli.commands import run_job_cmd as rjc
from app.webapp import observability
from src import instance_role
from src.app_config import AppConfig
from src.chief.events import job_failed as cjf
from src.chief.events import job_silent as cjs
from src.jobs.registry.config import Job, JobsConfig, save_jobs
from src.webapp_config import WebappConfig

# Bound at import: the unit conftest swaps the module's own for a no-op.
_REAL_ENSURE = observability.ensure_job_event_log_handler


@pytest.fixture
def event_log(tmp_path, monkeypatch):
    """The real handler on a temp file; ``event_log()`` reads what it holds."""
    path = tmp_path / "webapp" / "chief-doorbell.log"
    monkeypatch.setattr(observability, "_DOORBELL_LOG_PATH", path)
    monkeypatch.setattr(observability, "ensure_job_event_log_handler", _REAL_ENSURE)
    yield lambda: path.read_text(encoding="utf-8") if path.exists() else ""
    for handler in {*cjf.logger.handlers, *cjs.logger.handlers}:
        handler.close()


@pytest.fixture
def cfg(tmp_path, monkeypatch):
    """A canonical instance with a live chief, all of it in ``tmp_path``."""
    made = WebappConfig(
        chief_job_failures=True,
        chief_inbox_dir=str(tmp_path / "chief-inbox"),
        sessions_state_file=str(tmp_path / "sessions-state.json"),
        notify_on_failure=False,
    )
    monkeypatch.setattr(rjc, "load_webapp_config", lambda: made)
    monkeypatch.setattr(instance_role, "canonical_instance", lambda *a, **k: (True, "canonical"))
    monkeypatch.setattr(cjf.session_client, "list_sessions", lambda port: [
        {"session_id": "s1", "kind": "pty", "alive": True, "label": "chief"}])
    monkeypatch.setattr("src.notifications._push_to_devices", lambda *a, **k: None)
    return made


def _scheduled_failure(tmp_path):
    """One throwaway Job run the way Task Scheduler starts it: no run id."""
    script = tmp_path / "boom.py"
    script.write_text("import sys; print('boom'); sys.exit(1)\n", encoding="utf-8")
    save_jobs(JobsConfig(jobs=[Job(id="throwaway", name="Throwaway", script_path=str(script))]))
    return rjc.RunJobCommand(AppConfig()).execute(SimpleNamespace(
        job_id="throwaway", trigger="scheduled", run_id=None, params=None))


def test_a_scheduled_failure_is_one_event_and_one_logged_line(
    isolated_jobs, tmp_path, cfg, event_log
):
    assert _scheduled_failure(tmp_path) == 1
    (path,) = (tmp_path / "chief-inbox").glob("*.json")
    event = json.loads(path.read_text(encoding="utf-8"))
    assert (event["kind"], event["job_id"], event["trigger"], event["exit_code"]) == (
        "job-failed", "throwaway", "schedule", 1)
    (line,) = event_log().splitlines()
    assert "job-failed event for throwaway" in line
    assert event["run_id"] in line and path.name in line


def _switch_off(cfg, monkeypatch):
    cfg.chief_job_failures = False


def _not_canonical(cfg, monkeypatch):
    monkeypatch.setattr(instance_role, "canonical_instance", lambda *a, **k: (False, "linked-worktree"))


def _no_chief(cfg, monkeypatch):
    monkeypatch.setattr(cjf.session_client, "list_sessions", lambda port: [])


def _unreadable(cfg, monkeypatch):
    def refuse(port):
        raise cjf.session_client.SessionHostError("connection refused")
    monkeypatch.setattr(cjf.session_client, "list_sessions", refuse)


SKIPS = [
    (_switch_off, "chief_job_failures is off"),
    (_not_canonical, "non-canonical instance (linked-worktree)"),
    (_no_chief, "no live chief"),
    (_unreadable, "live chief not confirmed"),
]


@pytest.mark.parametrize("arrange,reason", SKIPS)
def test_each_skipped_failure_logs_its_reason_once(
    isolated_jobs, tmp_path, cfg, event_log, monkeypatch, arrange, reason
):
    arrange(cfg, monkeypatch)
    _scheduled_failure(tmp_path)
    assert not (tmp_path / "chief-inbox").exists()
    (line,) = [ln for ln in event_log().splitlines() if "throwaway" in ln]
    assert "job-failed event for throwaway run " in line and f"skipped: {reason}" in line


@pytest.mark.parametrize("arrange,reason", SKIPS)
def test_a_skipped_silence_warning_logs_its_reason(
    tmp_path, cfg, event_log, monkeypatch, arrange, reason
):
    observability.ensure_job_event_log_handler()
    arrange(cfg, monkeypatch)
    job = SimpleNamespace(id="quiet", name="Quiet", script_path=sys.executable)
    assert cjs.publish_job_silent(
        cfg, job, tmp_path / "run-1", quiet_seconds=60, bound_seconds=100) is None
    (line,) = [ln for ln in event_log().splitlines() if " quiet " in ln]
    assert "job-silent event for quiet run run-1 skipped: " + reason in line


def test_the_handler_is_attached_once_per_logger(event_log):
    observability.ensure_job_event_log_handler()
    observability.ensure_job_event_log_handler()
    for target in (cjf.logger, cjs.logger):
        assert len([h for h in target.handlers if isinstance(h, logging.FileHandler)]) == 1

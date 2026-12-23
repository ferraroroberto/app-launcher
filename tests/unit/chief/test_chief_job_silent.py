"""The job-silent chief mailbox event: a run quiet for half its watchdog bound.

The state dir is always a ``tmp_path``: nothing here touches the real chief
inbox. The chief and the canonical-instance facts are faked at their seams.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from src import instance_role
from src.chief.events import job_failed as cjf
from src.chief.events import job_silent as cjs


def _cfg(tmp_path, **over):
    base = dict(
        chief_job_failures=True,
        chief_inbox_dir=str(tmp_path / "chief-inbox"),
        projects_dir=str(tmp_path / "projects"),
    )
    base.update(over)
    return SimpleNamespace(**base)


def _job(tmp_path):
    return SimpleNamespace(
        id="snapshot",
        name="Snapshot freshness",
        script_path=str(tmp_path / "projects" / "sample-repo" / "scripts" / "snap.py"),
    )


def _run_dir(tmp_path, *, output="still working\n"):
    run_dir = tmp_path / "runs" / "20261218-040000"
    run_dir.mkdir(parents=True)
    (run_dir / "run.json").write_text(json.dumps({"trigger": "scheduled"}), encoding="utf-8")
    if output is not None:
        (run_dir / "output.log").write_text(output, encoding="utf-8")
    return run_dir


def _publish(tmp_path, cfg=None):
    cfg = cfg or _cfg(tmp_path)
    cjs.publish_job_silent(
        cfg, _job(tmp_path), _run_dir(tmp_path), quiet_seconds=1801, bound_seconds=3600
    )
    return cfg


def _events(cfg):
    inbox = Path(cfg.chief_inbox_dir)
    if not inbox.is_dir():
        return []
    return [
        json.loads(p.read_text(encoding="utf-8"))
        for p in sorted(inbox.iterdir())
        if p.name.endswith(".json") and not p.name.startswith(".")
    ]


@pytest.fixture
def armed(monkeypatch):
    monkeypatch.setattr(instance_role, "canonical_instance", lambda *a, **k: (True, "canonical"))
    monkeypatch.setattr(cjf, "chief_live", lambda *a, **k: True)


class TestEventShape:
    def test_is_the_job_failed_envelope_with_the_silent_differences(self, tmp_path, armed):
        job = _job(tmp_path)
        (event,) = _events(_publish(tmp_path))

        assert {k: event[k] for k in (
            "v", "kind", "event", "job_id", "job_name", "run_id", "exit_code",
            "outcome", "trigger", "script_path", "repo", "quiet_seconds",
            "bound_seconds", "excerpt", "excerpt_source",
        )} == {
            "v": 2, "kind": "job-silent", "event": "JobSilent", "job_id": "snapshot",
            "job_name": "Snapshot freshness", "run_id": "20261218-040000",
            "exit_code": None, "outcome": "silent", "trigger": "schedule",
            "script_path": job.script_path, "repo": "sample-repo", "quiet_seconds": 1801,
            "bound_seconds": 3600, "excerpt": "still working", "excerpt_source": "job-output",
        }
        for null_field in ("launcher_sid", "number", "dispatch_id"):
            assert event[null_field] is None

    def test_excerpt_is_capped_like_job_failed(self, tmp_path, armed):
        cfg = _cfg(tmp_path)
        cjs.publish_job_silent(
            cfg, _job(tmp_path), _run_dir(tmp_path, output="A" * 4000 + "B" * 1500),
            quiet_seconds=1, bound_seconds=2,
        )
        assert _events(cfg)[0]["excerpt"] == "B" * 1500


class TestPreconditions:
    @pytest.mark.parametrize("live", [False, None])
    def test_no_confirmed_chief_publishes_nothing(self, tmp_path, monkeypatch, live):
        monkeypatch.setattr(instance_role, "canonical_instance", lambda *a, **k: (True, "canonical"))
        monkeypatch.setattr(cjf, "chief_live", lambda *a, **k: live)
        assert not os.path.exists(_publish(tmp_path).chief_inbox_dir)

    @pytest.mark.parametrize("value", [False, "true", None])
    def test_switch_off_or_not_a_real_boolean_publishes_nothing(self, tmp_path, armed, value):
        cfg = _cfg(tmp_path, chief_job_failures=value)
        assert not os.path.exists(_publish(tmp_path, cfg).chief_inbox_dir)

    def test_non_canonical_instance_publishes_nothing(self, tmp_path, monkeypatch):
        monkeypatch.setattr(instance_role, "canonical_instance", lambda *a, **k: (False, "linked-worktree"))
        monkeypatch.setattr(cjf, "chief_live", lambda *a, **k: pytest.fail("must not look for a chief"))
        assert not os.path.exists(_publish(tmp_path).chief_inbox_dir)


def test_a_write_failure_is_logged_and_swallowed(tmp_path, armed, monkeypatch, caplog):
    monkeypatch.setattr(cjf.os, "replace", lambda *a: (_ for _ in ()).throw(OSError("disk full")))
    with caplog.at_level("WARNING"):
        cfg = _publish(tmp_path)
    assert "job-silent event for snapshot not published" in caplog.text
    assert not [n for n in os.listdir(cfg.chief_inbox_dir) if not n.startswith(".")]

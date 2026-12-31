"""A visible job's runner exits after recording its result, on a real console."""

from __future__ import annotations

import json
import subprocess
import sys
import time
from pathlib import Path

import pytest

from src.diagnostics import kill_process_tree

_ROOT = Path(__file__).resolve().parents[3]

# Runs the executor in its own process so ``sys.stdout`` is a real console.
_RUNNER = """
import sys
sys.path.insert(0, sys.argv[2])
from pathlib import Path
from types import SimpleNamespace
from app.cli.commands import run_job_cmd as rjc
from app.webapp import observability
from src.app_config import AppConfig
from src.jobs.history import history
from src.jobs.registry.config import Job, JobsConfig

root = Path(sys.argv[1])
history.JOBS_RUNS_DIR = root / "runs"
job = Job(id="demo", name="Demo", script_path=str(root / "fail.py"), visible=True)
rjc.load_jobs = lambda: JobsConfig(jobs=[job])
rjc._alert_failure = lambda *a, **k: None
observability.ensure_job_event_log_handler = lambda: None
observability.ensure_job_runner_log_handler = lambda target: None
args = SimpleNamespace(job_id="demo", trigger="manual", run_id="r1")
sys.exit(rjc.RunJobCommand(AppConfig()).execute(args))
"""


@pytest.mark.windows_only
def test_failed_visible_run_exits_when_a_character_straddles_two_reads(tmp_path: Path) -> None:
    # The two bytes of the last character land either side of the 4096-byte read.
    (tmp_path / "fail.py").write_text(
        "import sys\nsys.stdout.buffer.write(b'x' * 4095 + b'\\xc3\\xa9')\nsys.exit(2)\n",
        encoding="utf-8",
    )
    # A script file, as ``scripts/launcher.py`` is: ``-c`` ends this fault differently.
    (tmp_path / "runner.py").write_text(_RUNNER, encoding="utf-8")
    hidden = subprocess.STARTUPINFO()
    hidden.dwFlags = subprocess.STARTF_USESHOWWINDOW
    hidden.wShowWindow = 0  # SW_HIDE
    proc = subprocess.Popen(
        [sys.executable, str(tmp_path / "runner.py"), str(tmp_path), str(_ROOT)],
        cwd=str(_ROOT),
        creationflags=subprocess.CREATE_NEW_CONSOLE,
        startupinfo=hidden,
    )
    record_path = tmp_path / "runs" / "demo" / "r1" / "run.json"
    try:
        deadline = time.monotonic() + 60
        record: dict = {}
        while "finished_at" not in record:
            assert time.monotonic() < deadline, "the run never recorded a result"
            time.sleep(0.2)
            if record_path.exists():
                record = json.loads(record_path.read_text(encoding="utf-8"))
        assert proc.wait(timeout=10) == 1
        assert record["status"] == "failed"
    finally:
        if proc.poll() is None:
            kill_process_tree(proc.pid, 2.0)

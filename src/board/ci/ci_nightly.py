"""Adopter reds inside a green ``nightly-mac`` run.

project-scaffolding's ``nightly-mac`` workflow runs one job per adopter repo,
named after it, and ends green when only an adopter's own tests fail (its
``docs/mac-runner.md``, "What makes the run red"). The run's conclusion hides
those reds, so :mod:`src.board.ci.ci_runs` reads them from the job list. A red run
is the host repo's own (a scaffold cause or an unknown), so its jobs are never
split between adopters.
"""

from __future__ import annotations

import logging
import re
from typing import Any, Dict, List

logger = logging.getLogger(__name__)

WORKFLOW_PATH = ".github/workflows/nightly-mac.yml"
#: The jobs that belong to the run itself; every other job is named after a repo.
_RUN_JOBS = frozenset({"select", "report"})
_REPO_NAME = re.compile(r"^[A-Za-z0-9_.-]+$")
#: How the leg steps' names start; the workflow's other steps fail as a
#: consequence of a red leg (its closing READY step exits non-zero too).
_LEG_STEPS = ("Unit", "WebKit e2e", "iOS Simulator")
#: A leg's step name carries its settings in brackets ("Unit (..., one retry)").
_STEP_SETTINGS = re.compile(r"\s*\([^()]*\)$")


def _failed_legs(job: Dict[str, Any]) -> List[str]:
    """The failed leg steps; every failed step when none is a known leg."""
    failed = [
        _STEP_SETTINGS.sub("", str(step.get("name") or "?"))
        for step in job.get("steps") or []
        if step.get("conclusion") == "failure"
    ]
    return [name for name in failed if name.startswith(_LEG_STEPS)] or failed


def adopter_reds(host: str, run: Dict[str, Any], jobs: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """One entry per failed adopter job of ``host``'s green ``run``.

    Each is a :func:`src.board.ci.ci_runs.summarize` entry plus ``repo`` (the
    adopter), ``host``, ``legs`` (the failed legs) and ``started_at`` (the
    job's). ``head_sha`` is
    ``None``: the run's commit is the host's, not the adopter's tested one.
    """
    reds = []
    for job in jobs:
        name = str(job.get("name") or "")
        if job.get("conclusion") != "failure" or name in _RUN_JOBS:
            continue
        if not _REPO_NAME.match(name):
            logger.warning("⚠️ CI runs: %s run %s has a failed job naming no repo: %r", host, run.get("id"), name)
            continue
        reds.append({
            "repo": name,
            "host": host,
            "legs": _failed_legs(job),
            "workflow": str(run.get("name") or "?"),
            "run_id": run.get("id"),
            "run_url": job.get("html_url") or run.get("html_url"),
            "head_sha": None,
            "event": run.get("event"),
            "conclusion": job.get("conclusion"),
            "created_at": run.get("created_at"),
            "red_since": run.get("created_at"),
            "started_at": job.get("started_at"),
        })
    return reds

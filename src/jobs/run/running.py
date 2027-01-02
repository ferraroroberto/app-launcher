"""The running Jobs' root processes, for a reader that attributes their CPU.

local-llm-hub polls ``GET /api/jobs/running`` and counts the whole process tree
under each root pid as that Job's. The launcher measures no CPU itself.

The derived run index names the candidates in one query, so a poll never walks
the run history. ``run.json`` and the live process then decide: a root is listed
only when the process's create time matches the recorded one, so a pid Windows
has reused is never attributed to a finished Job.
"""

from __future__ import annotations

from typing import Any, Dict, List

import psutil

from src.jobs.history import history as jobs_history
from src.jobs.history import index as jobs_index
from src.jobs.run.run_status import RunStatus, run_status

# The executor stamps ``pid_create_time`` just after the spawn returns, so it
# trails the process's own create time by a fraction of a second.
_CREATE_TIME_TOLERANCE_SECONDS = 1.0


def running_job_roots() -> Dict[str, Any]:
    """``{"jobs": [...], "unconfirmed": n}`` for every run in ``running`` state.

    Each entry is ``job_id``, ``run_id``, ``pid`` and ``pid_create_time`` (the
    process's own, so a reader can compare it exactly). ``unconfirmed`` counts
    running records whose process could be neither confirmed nor ruled out: no
    pid yet, no recorded create time, or a process that cannot be read.
    """
    roots: List[Dict[str, Any]] = []
    unconfirmed = 0
    for job_id, run_id in jobs_index.running_run_keys():
        record = jobs_history.read_run(jobs_history.runs_dir(job_id) / run_id)
        if run_status(record) is not RunStatus.RUNNING:
            continue
        pid = record.get("pid")
        recorded = record.get("pid_create_time")
        if not isinstance(pid, int) or pid <= 0 or not isinstance(recorded, (int, float)):
            unconfirmed += 1
            continue
        try:
            created = psutil.Process(pid).create_time()
        except psutil.NoSuchProcess:
            continue
        except (psutil.Error, OSError):
            unconfirmed += 1
            continue
        if abs(created - recorded) > _CREATE_TIME_TOLERANCE_SECONDS:
            continue
        roots.append(
            {"job_id": job_id, "run_id": run_id, "pid": pid, "pid_create_time": created}
        )
    return {"jobs": roots, "unconfirmed": unconfirmed}

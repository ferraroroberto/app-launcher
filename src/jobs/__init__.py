"""Facade over the Jobs-tab backend.

This module re-exports the public surface of the focused modules below so
existing callers
(``from src.jobs import X`` / ``from src import jobs as jobs_mod;
jobs_mod.X(...)``) keep working unchanged:

* :mod:`src.jobs.schedule.schtasks` — Windows Task Scheduler sync + spawn helpers,
  and the deterministic next-fire arithmetic.
* :mod:`src.jobs.history.history` — run-history file storage (``run.json`` /
  ``output.log`` under ``webapp/jobs/<job_id>/<run_id>/``).
* :mod:`src.jobs.run.queue` — the cross-job mutex queue + chain dispatch.
* :mod:`src.jobs.history.stats` — run-duration percentiles, health, stuck-run
  detection.
* :mod:`src.jobs.run.reap` — reconciles a run record stranded ``running`` by an
  executor that died before finalising it.
* :mod:`src.jobs.schedule.coverage` — missed-fire coverage: a scheduled job whose
  Task Scheduler entry vanished, or whose slot passed with no run record.

New code should generally import directly from the module that actually
owns what it needs; this facade exists for backward compatibility and as
a convenient one-stop import for call sites that touch several of the
above (e.g. the webapp's jobs router).

Tests that need to patch module-internal state (e.g. ``JOBS_RUNS_DIR``,
``_run_schtasks``, ``spawn_run_job_detached`` as the mutex queue's default
spawn callable) must monkeypatch the module that actually *owns* that
state — ``src.jobs.history.history``, ``src.jobs.schedule.schtasks``, or ``src.jobs.run.queue``
respectively — not this facade. Patching a name re-exported here only
rebinds the facade's copy of the reference; it has no effect on the
owning module's own globals, which is what the real code reads.

The single executor that ever runs a job is
:class:`~app.cli.commands.run_job_cmd.RunJobCommand`. Task Scheduler
calls it with ``pythonw scripts/launcher.py run-job <id>``; the webapp's
``POST /api/jobs/<id>/run`` route spawns the same command detached and
returns the new ``run_id`` immediately.
"""

from __future__ import annotations

from src.jobs.history.history import (
    JOBS_RUNS_DIR,
    MAX_RUNS_PER_JOB,
    is_running,
    latest_run,
    list_artifacts,
    list_runs,
    new_run_dir,
    new_run_id,
    prune_runs,
    read_output_tail,
    read_run,
    read_webhook_payload,
    runs_dir,
    write_run_json,
    write_webhook_payload,
)
from src.jobs.history.stats import (
    consecutive_failed_runs,
    cooldown_check,
    derived_runtime_ceiling_seconds,
    invalidate_stats_cache,
    is_stuck,
    run_stats,
    stuck_threshold_seconds,
)
from src.jobs.run.queue import (
    JOBS_QUEUE_PATH,
    admit_and_spawn,
    dispatch_chain_run,
    drain_mutex_queue,
    enqueue_mutex,
    fire_chain,
    mutex_collision,
    peek_mutex_queue,
    pop_mutex_entry,
    release_group,
    seed_run_meta,
    settle_failed_start,
)
from src.jobs.run.reap import reap_stranded_runs
from src.jobs.run.spawn import resolve_venv_python, spawn_run_job_detached
from src.jobs.schedule.coverage import (
    coverage_for_job,
    invalidate_coverage_cache,
    scan_coverage,
)
from src.jobs.schedule.next_fire import (
    FREQUENT_SCHEDULE_TYPES,
    next_fire,
    upcoming_fires,
)
from src.jobs.schedule.schtasks import (
    TASK_FOLDER_PREFIX,
    TASK_NAMESPACE,
    _run_schtasks,  # noqa: F401 -- re-exported for tests that monkeypatch it here
    delete_schtasks,
    invalidate_next_run_cache,
    list_known_tasks,
    query_next_run,
    registered_task_principals,
    schedule_argv_parts,
    sync_schtasks,
    task_names_for,
    task_run_command,
)
from src.jobs.schedule.session_less_registration import registration_script

__all__ = [
    "JOBS_RUNS_DIR",
    "MAX_RUNS_PER_JOB",
    "JOBS_QUEUE_PATH",
    "TASK_NAMESPACE",
    "TASK_FOLDER_PREFIX",
    "FREQUENT_SCHEDULE_TYPES",
    "resolve_venv_python",
    "task_run_command",
    "spawn_run_job_detached",
    "task_names_for",
    "schedule_argv_parts",
    "list_known_tasks",
    "delete_schtasks",
    "sync_schtasks",
    "invalidate_next_run_cache",
    "query_next_run",
    "registered_task_principals",
    "registration_script",
    "next_fire",
    "upcoming_fires",
    "runs_dir",
    "new_run_id",
    "new_run_dir",
    "write_run_json",
    "read_run",
    "list_runs",
    "list_artifacts",
    "latest_run",
    "is_running",
    "prune_runs",
    "read_output_tail",
    "read_webhook_payload",
    "write_webhook_payload",
    "enqueue_mutex",
    "pop_mutex_entry",
    "peek_mutex_queue",
    "mutex_collision",
    "seed_run_meta",
    "admit_and_spawn",
    "dispatch_chain_run",
    "drain_mutex_queue",
    "fire_chain",
    "release_group",
    "settle_failed_start",
    "run_stats",
    "invalidate_stats_cache",
    "is_stuck",
    "stuck_threshold_seconds",
    "derived_runtime_ceiling_seconds",
    "consecutive_failed_runs",
    "cooldown_check",
    "reap_stranded_runs",
    "coverage_for_job",
    "scan_coverage",
    "invalidate_coverage_cache",
]

"""A run that failed before its child process existed.

Every writer of such a failure stamps the run record with a short reason class
(:data:`FIELD`), and :func:`src.notifications.notify_failure` reads it there,
so the executor, the mutex queue, the run route and the reaper all alert the
same way. The class carries no path, secret name or error text: it is safe on
any channel, and the detail stays in the run's own record.

A Job that is broken this way fails at every fire, so it alerts once per
failure streak: the runs since one last got as far as a child process. Whether
the owner and the chief were already told rides on each record of the streak
rather than only on its first, because history is pruned to a few runs and the
first is soon gone. The two are tracked apart: a chief that was not running at
the first failure still hears of the streak once it is.

Only the alerts follow the streak. Every such run fires the Job's
``on_failure`` chain and releases its mutex group, as a finished failed run
does (:func:`src.jobs.run.queue.settle_failed_start`).
"""

from __future__ import annotations

import logging
from enum import StrEnum
from pathlib import Path
from typing import Any, Mapping, NamedTuple, Optional

from src.jobs.history.history import list_runs, write_run_json
from src.jobs.run.run_status import RunStatus, run_status
from src.jobs.run.script_missing import script_absent

logger = logging.getLogger(__name__)

FIELD = "pre_start_failure"
#: Set by the reaper on a run whose ``on_failure`` chain has yet to fire.
CHAIN_DUE = "pre_start_chain_due"
_OWNER_TOLD = "pre_start_owner_told"
_CHIEF_TOLD = "pre_start_chief_told"

#: The states that say whether the Job can start. A queued, pending, skipped or
#: dry-run-check record has not tried yet, so it neither ends nor joins a streak.
_TRIED = frozenset({RunStatus.RUNNING, RunStatus.SUCCESS, RunStatus.FAILED})


class PreStart(StrEnum):
    """Why no child process was started."""

    SPAWN_ERROR = "spawn-error"
    SCRIPT_MISSING = "script-missing"
    ENV_MISSING = "env-missing"
    BAD_COMMAND = "bad-command"


class Told(NamedTuple):
    """Who was already alerted in the current failure streak."""

    owner: bool = False
    chief: bool = False


def classify(job: Any, exc: Exception) -> PreStart:
    """The reason class of an error raised while building or spawning ``job``."""
    if script_absent(job) is True:
        return PreStart.SCRIPT_MISSING
    return PreStart.BAD_COMMAND if isinstance(exc, ValueError) else PreStart.SPAWN_ERROR


def reason_of(record: Mapping[str, Any]) -> Optional[str]:
    """The record's reason class, or ``None`` for a run that did start."""
    reason = record.get(FIELD)
    return str(reason) if reason else None


def told_in_streak(job_id: str, run_id: str) -> Told:
    """Who heard about the streak ``run_id`` continues; nobody when it opens one."""
    for record in list_runs(job_id):
        if record.get("run_id") == run_id or run_status(record) not in _TRIED:
            continue
        if reason_of(record) is None:
            return Told()
        return Told(
            owner=record.get(_OWNER_TOLD) is True, chief=record.get(_CHIEF_TOLD) is True
        )
    return Told()


def mark_told(run_dir: Path, told: Told) -> None:
    """Carry the streak's told flags onto this run's record."""
    write_run_json(run_dir, **{_OWNER_TOLD: told.owner, _CHIEF_TOLD: told.chief})


def alert(job: Any, run_dir: Path) -> None:
    """Alert for a pre-start failure just recorded in ``run_dir``. Never raises."""
    # Local import: ``src.notifications`` reaches the ``src.jobs`` package,
    # whose ``__init__`` loads the queue, which imports this module.
    from src.notifications import notify_failure
    from src.webapp_config import load_webapp_config

    try:
        cfg = load_webapp_config()
    except Exception as exc:  # noqa: BLE001 — the caller's own bookkeeping must go on
        logger.warning(f"⚠️  pre-start alert: could not load webapp config: {exc}")
        return
    notify_failure(cfg, job, run_dir, status=RunStatus.FAILED, exit_code=None)

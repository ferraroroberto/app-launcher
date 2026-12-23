"""Start an admitted run in its own Job's Windows session.

A detached child inherits its parent's session, so a run the mutex drain or a
chain hop spawns would land in the releasing executor's session: a
``session_less`` Job on the desktop, or a desktop Job in session 0. Only Task
Scheduler can start a process in the other kind of session, so a run whose
Job belongs there is handed to the Job's registered task.

A task's action is fixed (``run-job <id>``), so the run id travels on the run
record: the releaser marks it ``released_via = "task"`` and the executor the
task starts claims it (:func:`adopt_handed_off_run`). Where no hand-off is
possible the run is spawned directly and ``release_note`` says why. A run the
task accepted but never started stays ``pending`` until the reaper fails it.
"""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Any, Callable, Dict, Optional

import psutil

from src.desktop.session_kind import current_session_id
from src.jobs.history.history import (
    list_runs,
    read_run,
    runs_dir,
    write_run_json,
    write_run_json_if,
)
from src.jobs.registry.config import Job, get_by_id, load_jobs
from src.jobs.run.run_status import RunStatus, is_active, run_status
from src.jobs.schedule import schtasks

logger = logging.getLogger(__name__)

Spawn = Callable[[str, str, str, Optional[Dict[str, Any]]], int]

VIA_TASK = "task"
VIA_TASK_ADOPTED = "task-adopted"
VIA_DIRECT = "direct"
_HANDED_OFF_NOTE = "handed to the Job's own scheduled task"
#: ``session_id`` when the host would not say (or has no Windows sessions).
UNKNOWN_SESSION = "unknown"


def _in_wrong_session(job: Job, session_id: Optional[int]) -> bool:
    """True when ``session_id`` is known and is not the kind ``job`` belongs in."""
    if session_id is None:
        return False
    return job.session_less != (session_id == 0)


def _user_is_logged_on() -> bool:
    """Whether this account has a desktop session an interactive task can use."""
    try:
        me = psutil.Process().username().rsplit("\\", 1)[-1].lower()
        return any(u.name.lower() == me for u in psutil.users())
    except (psutil.Error, OSError) as exc:
        logger.warning(f"⚠️  release: logged-on users unreadable: {exc}")
        return False


def _hand_off_blocker(job: Job, run_id: str) -> Optional[str]:
    """Why ``job``'s task cannot take this run, or ``None`` when it can."""
    if job.schedule.type == "none":
        return "the Job has no scheduled task to start it under its own principal"
    # A task ignores a start while its previous instance runs.
    if any(is_active(r) and r.get("run_id") != run_id for r in list_runs(job.id)):
        return "another run of the Job is active, so its task would ignore the start"
    if not job.session_less and not _user_is_logged_on():
        return "no logged-on desktop session was found for its task"
    return None


def _hand_off(job: Job, run_id: str, trigger: str) -> bool:
    """Ask Task Scheduler to start the run. ``False`` when it must be spawned here."""
    run_dir = runs_dir(job.id) / run_id
    blocker = _hand_off_blocker(job, run_id)
    if blocker is not None:
        write_run_json(run_dir, released_via=VIA_DIRECT, release_note=blocker)
        logger.warning(f"⚠️  release {job.id}/{run_id} in this session: {blocker}")
        return False
    # Marked before the start, so the executor can never look too early.
    # ``started_at`` restarts the reaper's never-started clock, which would
    # otherwise count the time the run spent queued.
    write_run_json(
        run_dir,
        released_via=VIA_TASK,
        release_note=_HANDED_OFF_NOTE,
        status=RunStatus.PENDING,
        trigger=trigger,
        started_at=datetime.now().isoformat(timespec="seconds"),
    )
    started, reason = schtasks.start_task(schtasks.task_names_for(job)[0])
    if started:
        logger.info(f"🪟 handed {job.id}/{run_id} to its scheduled task (trigger={trigger})")
        return True
    if started is None:
        # It may have been started: a second spawn could run the Job twice.
        logger.warning(
            f"⚠️  release {job.id}/{run_id}: start not confirmed, left pending ({reason})"
        )
        return True
    refused = f"its scheduled task refused to start: {reason}"
    withdrawn = write_run_json_if(
        run_dir, _awaits_adoption, released_via=VIA_DIRECT, release_note=refused
    )
    logger.warning(f"⚠️  release {job.id}/{run_id}: {refused}")
    return not withdrawn


def release_run(
    job_id: str, run_id: str, trigger: str, params: Optional[Dict[str, Any]], spawn: Spawn
) -> None:
    """Start an admitted run in its Job's own session, through ``spawn`` when
    this process already is there or no hand-off is possible.

    Raises what ``spawn`` raises.
    """
    job = get_by_id(load_jobs(), job_id)
    if job is not None and _in_wrong_session(job, current_session_id()):
        if _hand_off(job, run_id, trigger):
            return
    spawn(job_id, run_id, trigger, params)


def _awaits_adoption(record: Dict[str, Any]) -> bool:
    return run_status(record) is RunStatus.PENDING and record.get("released_via") == VIA_TASK


def adopt_handed_off_run(job: Job) -> Optional[Dict[str, Any]]:
    """Claim the oldest run of ``job`` handed to its task, or ``None``.

    The claim is a guarded write under the run lock, so of two executors
    starting at once only one takes the run.
    """
    waiting = [r for r in list_runs(job.id) if _awaits_adoption(r) and r.get("run_id")]
    for record in sorted(waiting, key=lambda r: str(r["run_id"])):
        run_dir = runs_dir(job.id) / str(record["run_id"])
        if write_run_json_if(run_dir, _awaits_adoption, released_via=VIA_TASK_ADOPTED):
            logger.info(f"🪟 run-job {job.id} adopted the handed-off run {run_dir.name}")
            return record
    return None


def session_fields(job: Job, trigger: str, run_id: str) -> Dict[str, Any]:
    """The ``session_id`` this process runs in, plus a ``session_note`` with
    the reason when that is not the kind of session ``job`` belongs in."""
    session_id = current_session_id()
    fields: Dict[str, Any] = {
        "session_id": UNKNOWN_SESSION if session_id is None else session_id
    }
    if _in_wrong_session(job, session_id):
        kind = "session-less" if job.session_less else "desktop"
        reason = (read_run(runs_dir(job.id) / run_id) or {}).get("release_note")
        fields["session_note"] = (
            f"{kind} Job ran in session {session_id}: "
            f"{reason or f'started there directly (trigger {trigger})'}"
        )
    return fields

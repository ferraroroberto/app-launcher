"""Publish a quiet Job run into the chief mailbox, before the watchdog kills it.

One ``kind: "job-silent"`` v2 event per run that has produced no output for
half its watchdog bound (``no_output_seconds``) and is still alive, so the
owner hears about a stuck run at the half-way mark instead of only after the
kill (which still publishes the unchanged ``job-failed`` event).

The envelope is :func:`src.chief.job_failed.build_event`'s, with ``outcome:
"silent"`` and ``exit_code: null`` (the run is still going), plus
``quiet_seconds`` and ``bound_seconds``. The preconditions are the job-failed
ones and share its ``chief_job_failures`` switch: this is the canonical
instance, and the session-host lists a live chief. The chief only tells the
owner; it never re-runs or stops the run.

Best-effort like every chief channel: every failure is logged and swallowed.
"""

from __future__ import annotations

import logging
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Optional

from src import instance_role
from src.chief import job_failed
from src.chief_session_end import publish as publish_event

logger = logging.getLogger(__name__)

KIND = "job-silent"
EVENT_NAME = "JobSilent"
OUTCOME = "silent"


def build_event(
    cfg: Any,
    job: Any,
    run_dir: Path,
    *,
    quiet_seconds: int,
    bound_seconds: int,
    now: Optional[datetime] = None,
) -> Dict[str, Any]:
    event = job_failed.build_event(
        cfg, job, run_dir, exit_code=None, outcome=OUTCOME, now=now
    )
    event.update(
        kind=KIND,
        event=EVENT_NAME,
        quiet_seconds=int(quiet_seconds),
        bound_seconds=int(bound_seconds),
    )
    return event


def publish_job_silent(
    cfg: Any,
    job: Any,
    run_dir: Path,
    *,
    quiet_seconds: int,
    bound_seconds: int,
) -> Optional[Path]:
    """Publish one job-silent event if every precondition holds, else ``None``."""
    try:
        if getattr(cfg, "chief_job_failures", False) is not True:
            return None
        canonical, reason = instance_role.canonical_instance()
        if not canonical:
            logger.info(f"ℹ️ job-silent event skipped: non-canonical instance ({reason})")
            return None
        if job_failed.chief_live(cfg, KIND) is not True:
            return None
        path = publish_event(
            Path(cfg.chief_inbox_dir),
            build_event(
                cfg, job, run_dir,
                quiet_seconds=quiet_seconds, bound_seconds=bound_seconds,
            ),
        )
    except Exception as exc:  # noqa: BLE001 — never disturb the run
        logger.warning(f"⚠️ job-silent event for {job.id} not published: {exc}")
        return None
    logger.info(f"✅ job-silent event for {job.id} run {run_dir.name} → {path.name}")
    return path

"""Fire the chief's due plan reminders from the chief tick.

The chief stores a follow-up with fleet-config's ``chief_ops.py plan remind``.
fleet-config owns the due rule, the ``reminder`` mailbox event and the
``fired_at`` mark, all inside one hold of the plan's lock (``chief_ops.py plan
fire-reminders``; contract in fleet-config ``docs/chief-plan.md``). This module
decides when that call is worth a process and hands it what only the launcher
knows: the finished runs of the Jobs the pending reminders wait on. It never
writes the plan or the mailbox, and the event lands in the ``chief-inbox/``
beside the plan file.

The check before the call mirrors the due rule so a quiet tick spawns nothing.
fleet-config decides again under the lock, so a stale or repeated call
publishes nothing twice. A fact that cannot be read leaves the reminder pending
and is logged as undetermined, once until it changes.
"""

from __future__ import annotations

import json
import logging
import os
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Set, Tuple

from src.jobs.history.history import list_runs, parse_stamp
from src.jobs.registry.config import job_for
from src.jobs.run.run_status import FINISHED, run_status
from src.subprocess_flags import NO_WINDOW

logger = logging.getLogger(__name__)

AFTER_JOB = "after-job:"
#: Interpreter start plus fleet-config's 5 s wait for a busy plan lock, with room
#: for a loaded box.
CLI_TIMEOUT_SECONDS = 30.0

RunFacts = Dict[str, List[Dict[str, str]]]


def _utc(value: str) -> Optional[datetime]:
    """An ISO time that names its offset, as UTC to the second; else ``None``."""
    try:
        moment = datetime.fromisoformat(value)
    except ValueError:
        return None
    if moment.utcoffset() is None:
        return None
    return moment.astimezone(timezone.utc).replace(microsecond=0)


def run_facts(job_id: str) -> Optional[List[Dict[str, str]]]:
    """``job_id``'s finished runs in the shape ``fire-reminders --runs`` takes.

    ``None`` when the job or its history cannot be read. A record that cannot be
    read, or a finished one with no readable finish time, keeps only its
    ``run_id``, which counts as unknown. A run still going, or a fire that
    started no child, is not a finished run.
    """
    if job_for(job_id) is None:
        return None
    try:
        records = list_runs(job_id)
    except OSError as exc:
        logger.debug("run history of %s unreadable: %s", job_id, exc)
        return None
    facts: List[Dict[str, str]] = []
    for record in records:
        status = run_status(record)
        if status is None:
            facts.append({"run_id": record["run_id"]})
        elif status in FINISHED:
            fact = {"run_id": record["run_id"], "outcome": record["outcome"]}
            finished = parse_stamp(record.get("finished_at"))
            if finished is not None:
                # run.json stamps are naive local time; astimezone reads them so.
                fact["finished_at"] = finished.astimezone(timezone.utc).isoformat()
            facts.append(fact)
    return facts


def _may_be_due(row: Mapping[str, str], now: datetime, runs: RunFacts) -> Tuple[bool, str]:
    """``(worth the call, why it is undetermined)`` for one unfired reminder."""
    when = row["when"]
    if not when.startswith(AFTER_JOB):
        due = _utc(when)
        if due is None:
            return False, "its time cannot be read"
        return due <= now, ""
    job_id = when[len(AFTER_JOB):]
    records = runs.get(job_id)
    if records is None:
        return False, f"no readable run records for job {job_id}"
    set_at = _utc(row["set_at"])
    if set_at is None:
        return False, "its set_at cannot be read"
    finished = [_utc(record.get("finished_at", "")) for record in records]
    if any(stamp is not None and stamp > set_at for stamp in finished):
        return True, ""
    unreadable = finished.count(None)
    return False, f"{unreadable} unreadable run record(s) for job {job_id}" if unreadable else ""


def cli_argv(fleet_config_dir: str) -> List[str]:
    """fleet-config's venv python and ``chief_ops.py``, or ``FileNotFoundError``."""
    if fleet_config_dir.strip():
        root = Path(fleet_config_dir)
        script = root / "skills" / "_lib" / "chief_ops.py"
        for rel in (("Scripts", "python.exe"), ("bin", "python")):
            python = root.joinpath(".venv", *rel)
            if script.is_file() and python.is_file():
                return [str(python), str(script)]
    raise FileNotFoundError("fleet-config's chief_ops.py or its .venv is missing")


def run_chief_ops(fleet_config_dir: str, args: List[str], stdin: str = "",
                  timeout: float = CLI_TIMEOUT_SECONDS) -> Tuple[int, str, str]:
    """One ``chief_ops.py`` call as ``(exit code, stdout, stderr)``; a timeout or
    a missing fleet-config raises."""
    proc = subprocess.run(  # noqa: S603 — fleet-config's own script; args built here
        cli_argv(fleet_config_dir) + args,
        input=stdin,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        creationflags=NO_WINDOW,
        env={**os.environ, "PYTHONUTF8": "1"},
    )
    return proc.returncode, proc.stdout, proc.stderr


def _run_cli(fleet_config_dir: str, args: List[str], stdin: str) -> Tuple[int, str, str]:
    """The reminder call. Tests replace this."""
    return run_chief_ops(fleet_config_dir, args, stdin)


def _fire(fleet_config_dir: str, plan_file: str, now: datetime, runs: RunFacts) -> List[str]:
    """Run ``plan fire-reminders``; returns what it could not establish."""
    args = ["plan", "--plan-file", plan_file, "fire-reminders",
            "--now", now.strftime("%Y-%m-%dT%H:%M:%SZ"), "--runs", "-"]
    try:
        code, out, err = _run_cli(fleet_config_dir, args, json.dumps(runs))
    except (OSError, subprocess.SubprocessError) as exc:
        return [f"fire-reminders did not finish, outcome unconfirmed ({type(exc).__name__}: {exc})"]
    problems: List[str] = []
    summarised = False
    for line in out.splitlines():
        summarised = summarised or line.startswith("REMINDERS=")
        if line.startswith("REMINDER_FIRED="):
            logger.info("🔔 chief reminder fired: %s", line)
        elif line.startswith(("REMINDER_UNKNOWN=", "REMINDERS=unknown")):
            problems.append(line)
    if not summarised:
        detail = (err.strip().splitlines() or ["no output"])[-1]
        problems.append(f"fire-reminders exited {code} with no REMINDERS= line: {detail}")
    return problems


class ReminderCheck:
    """The reminder step of the chief tick; remembers what it already logged."""

    def __init__(self) -> None:
        self._logged: Set[str] = set()

    def step(self, fleet_config_dir: str, plan_file: str, plan: Mapping[str, Any],
             now: datetime) -> None:
        """Fire what is due. ``plan`` is :func:`src.chief.planning.plan.read_plan_index`'s
        result for ``plan_file``, already read by the tick."""
        now = now.astimezone(timezone.utc).replace(microsecond=0)
        problems: List[str] = []
        rows = plan.get("reminders")
        if plan["state"] != "ok":
            problems.append("the chief plan is unreadable")
        elif rows is None:
            problems.append("the chief plan's reminders are not a list")
        pending = [row for row in rows or [] if not row["fired_at"]]

        job_ids = {row["when"][len(AFTER_JOB):] for row in pending if row["when"].startswith(AFTER_JOB)}
        runs: RunFacts = {}
        for job_id in sorted(job_ids):
            facts = run_facts(job_id)
            if facts is not None:
                runs[job_id] = facts

        due = False
        for row in pending:
            worth, why = _may_be_due(row, now, runs)
            due = due or worth
            if why:
                problems.append(f"{row['id']} {row['ref']} when={row['when']}: {why}")
        if due:
            problems += _fire(fleet_config_dir, plan_file, now, runs)

        for problem in problems:
            if problem not in self._logged:
                logger.warning("⚠️ chief reminders undetermined: %s", problem)
        self._logged = set(problems)

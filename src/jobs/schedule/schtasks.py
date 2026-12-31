"""Windows Task Scheduler sync + spawn helpers for the Jobs tab.

Every :class:`~src.jobs.registry.config.Job` with a non-``none`` schedule
materialises as one or more entries under the ``\\AppLauncher\\`` Task
Scheduler folder. ``daily_times`` jobs fan out into
``\\AppLauncher\\<id>-1``, ``…-2``, … so a single schedule with three
wake-ups becomes three Task Scheduler entries pointing at the same
executor.

The deterministic "next fire" arithmetic (:func:`next_fire` /
:func:`upcoming_fires`) lives in :mod:`src.jobs.schedule.next_fire`.

The single executor that ever runs a job is
:class:`~app.cli.commands.run_job_cmd.RunJobCommand`. Task Scheduler
calls it with ``pythonw scripts/launcher.py run-job <id>``; the webapp's
``POST /api/jobs/<id>/run`` route spawns the same command detached and
returns the new ``run_id`` immediately.

Split out of :mod:`src.jobs` — run-history file storage lives
in :mod:`src.jobs.history.history`, the mutex queue in :mod:`src.jobs.run.queue`, and
percentiles/health in :mod:`src.jobs.history.stats`.
"""

from __future__ import annotations

import logging
import re
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager, suppress
from pathlib import Path
from threading import Lock
from typing import (
    Any,
    Callable,
    Container,
    Dict,
    Iterable,
    Iterator,
    List,
    Optional,
    Tuple,
)
from xml.sax.saxutils import escape

from src.jobs.registry.config import Job, Schedule, load_jobs
from src.jobs.registry.naming import entry_names
from src.jobs.run.spawn import launcher_py, launcher_python
from src.subprocess_flags import NO_WINDOW

logger = logging.getLogger(__name__)

TASK_NAMESPACE = "AppLauncher"
TASK_FOLDER_PREFIX = f"\\{TASK_NAMESPACE}\\"

# Process-local TTL cache of the bulk schtasks "Next Run Time" query. The
# original Jobs-tab v1 shelled out to schtasks once per job, per /api/jobs
# poll (every 3 s while the tab was open) — N+1 fork+exec on Windows for
# what is effectively a static schedule. Reset by
# `invalidate_next_run_cache` whenever sync/delete writes change Task
# Scheduler state.
_NEXT_RUN_TTL_SECONDS = 30.0
_next_run_cache: Optional[Tuple[float, Dict[str, Optional[str]]]] = None
_next_run_lock = Lock()

# Defensive upper bound when blind-deleting daily_times variants without
# a query first. 24 covers every hour of the day with headroom.
_MAX_DAILY_TIMES_VARIANTS = 24


# ----------------------------------------------------------- schtasks I/O


#: ``schtasks.exe`` writes the **OEM** code page (cp850 on this fleet), which
#: is not valid UTF-8. Decoding is pinned here rather than left to the ambient
#: locale because the webapp is spawned with ``PYTHONUTF8=1`` /
#: ``PYTHONIOENCODING=utf-8`` (``app/webapp/manager.py``), which makes
#: ``text=True`` decode as UTF-8 — and a UTF-8 decode of OEM bytes yields *no
#: stdout at all*, so `_bulk_records` concluded "query failed" and every
#: schtasks-backed feature degraded silently: blank ``next_run`` on all 20
#: jobs and the structural half of missed-fire coverage stuck at ``unknown``
#: fleet-wide, for weeks. ``errors="replace"`` keeps one odd byte
#: from costing the whole query — a mangled character in a task name is
#: recoverable, a dead scheduler view is not.
#: ``oem`` is a Windows-only codec name; elsewhere there is no schtasks to
#: decode, and the lookup of an unknown codec would raise before the missing
#: executable could be reported as such.
SCHTASKS_ENCODING = "oem" if sys.platform == "win32" else "utf-8"
SCHTASKS_ENCODING_ERRORS = "replace"

#: One schtasks call (query, create, delete, or the PowerShell power-policy
#: update) finishes in a second or two; a bulk query over ~20 jobs on a loaded
#: box stays well inside 60 s, and a wedged Task Scheduler must not hold the
#: jobs API thread forever.
SCHTASKS_TIMEOUT_S = 60
#: How long to collect a killed child's output. A process it started can hold
#: the pipe open long after the kill, so this wait has a limit of its own.
SCHTASKS_REAP_WAIT_S = 5
#: The conventional "timed out" exit status (GNU ``timeout``), so a log reader
#: can tell it from a real schtasks failure code.
SCHTASKS_TIMEOUT_RC = 124
#: The shell's "command not found" status, for a host with no schtasks.
SCHTASKS_NOT_FOUND_RC = 127


#: The one place a process is started from here; the test suite replaces it.
_popen = subprocess.Popen


def _run_schtasks(argv: List[str]) -> subprocess.CompletedProcess:
    """Invoke ``schtasks.exe`` with ``argv``. Module-level so tests can mock it.

    A call that outlives ``SCHTASKS_TIMEOUT_S`` comes back as a failed result
    (rc ``SCHTASKS_TIMEOUT_RC``, stderr naming the timeout), so every caller's
    existing non-zero handling reports it as its own condition. It returns at
    most ``SCHTASKS_REAP_WAIT_S`` later, whether or not the child exited."""
    try:
        proc = _popen(
            argv,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            creationflags=NO_WINDOW,
            encoding=SCHTASKS_ENCODING,
            errors=SCHTASKS_ENCODING_ERRORS,
        )
    except FileNotFoundError:
        # No Task Scheduler on this host (anything but Windows): a failed call
        # like any other, so every caller reports the query as unknown.
        message = "schtasks is not available on this host"
        logger.warning("⚠️  %s", message)
        return subprocess.CompletedProcess(argv, SCHTASKS_NOT_FOUND_RC, stdout="", stderr=message)
    try:
        stdout, stderr = proc.communicate(timeout=SCHTASKS_TIMEOUT_S)
    except subprocess.TimeoutExpired:
        message = f"schtasks timed out after {SCHTASKS_TIMEOUT_S}s"
        logger.warning("⚠️  %s: %s", message, " ".join(argv[:3]))
        _kill_and_reap(proc)
        return subprocess.CompletedProcess(argv, SCHTASKS_TIMEOUT_RC, stdout="", stderr=message)
    return subprocess.CompletedProcess(argv, proc.returncode, stdout=stdout, stderr=stderr)


def _kill_and_reap(proc: subprocess.Popen) -> None:
    """Kill ``proc`` and wait a bounded time for it, abandoning it after that."""
    # Windows refuses to terminate a process that is still on its way out.
    with suppress(OSError):
        proc.kill()
    try:
        proc.communicate(timeout=SCHTASKS_REAP_WAIT_S)
    except subprocess.TimeoutExpired:
        logger.warning(
            "⚠️  schtasks output still open %ss after the kill (pid %s), abandoned",
            SCHTASKS_REAP_WAIT_S, proc.pid,
        )


#: Absolute Windows PowerShell 5.1 — never the bare ``pwsh`` execution-alias
#: stub, which is a 0-byte WindowsApps reparse point that fails when spawned
#: non-interactively (global CLAUDE.md "Windows PowerShell in spawned
#: commands"; same constant as ``src/session_host.py`` and
#: ``src/jobs_kinds/powershell.py`` — not shared across modules to keep this
#: one self-contained).
_POWERSHELL_EXE = r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe"


def _ps_quote(value: str) -> str:
    """Escape ``value`` for embedding inside a PowerShell single-quoted string."""
    return value.replace("'", "''")


def _apply_power_policy(
    names: List[str],
    runner: Callable[[List[str]], subprocess.CompletedProcess],
) -> None:
    """Flip the on-battery power policy for every task in ``names``.

    ``schtasks /Create`` has no CLI flags for ``DisallowStartIfOnBatteries``,
    ``StopIfGoingOnBatteries`` or ``StartWhenAvailable`` — Windows applies its
    restrictive defaults (``True``/``True``/``False``). This host runs on an
    APC Smart-UPS, which Windows' ``Win32_Battery`` reports as a battery, so
    those defaults mean a mains loss *would* let Task Scheduler terminate
    every running job and skip every slot that elapses on battery, with no
    catch-up. The hazard is real and standing — the home app's UPS
    monitor logs a genuine mains loss to its ``logs/power.jsonl`` roughly
    monthly — which is why this guard stays.

    It is a guard against a hazard, **not** a fix for a diagnosed incident:
    no observed job failure on this host has been traced to this mechanism,
    and a Windows Update reboot or a logged-out session both look the same
    as a battery skip from the job history alone — don't attribute a missed
    run to power policy on that evidence. **A silently-skipped scheduled
    task is far more likely to be the logon-type gap**: every
    ``\\AppLauncher\\`` task is registered ``LogonType=InteractiveToken``,
    so none of them run at all while the machine sits logged out. Check
    that before suspecting power.

    ``schtasks /Change`` has no equivalent flags either, so this is a
    follow-up ``Set-ScheduledTask`` write per created task — batched into a
    single ``powershell.exe`` spawn (rather than one per task) so an N-slot
    ``daily_times`` job costs one extra process, not N. Reads the existing
    ``Settings`` object first and flips only these three fields, so every
    other schtasks-applied default (execution time limit, compatibility,
    ...) survives untouched.

    ``WakeToRun`` is deliberately left alone — waking the machine overnight
    is a separate behavioural call, not part of this fix.

    Best-effort: a failure here is logged and swallowed. The task(s) still
    exist and still run under Task Scheduler's restrictive defaults, which
    is the pre-existing gap, not a new regression introduced by this call.
    """
    if not names:
        return
    statements = ["$ErrorActionPreference = 'Stop'"]
    quoted_folder = _ps_quote(TASK_FOLDER_PREFIX)
    for full_name in names:
        task_name = _ps_quote(full_name[len(TASK_FOLDER_PREFIX):])
        statements.append(
            f"$t = Get-ScheduledTask -TaskPath '{quoted_folder}' -TaskName '{task_name}'; "
            "$s = $t.Settings; "
            "$s.DisallowStartIfOnBatteries = $false; "
            "$s.StopIfGoingOnBatteries = $false; "
            "$s.StartWhenAvailable = $true; "
            f"Set-ScheduledTask -TaskPath '{quoted_folder}' -TaskName '{task_name}' "
            "-Settings $s | Out-Null"
        )
    argv = [
        _POWERSHELL_EXE,
        "-NoProfile",
        "-NonInteractive",
        "-Command",
        "; ".join(statements),
    ]
    proc = runner(argv)
    if proc.returncode != 0:
        logger.warning(
            "⚠️  on-battery power-policy update failed for %s: rc=%s stderr=%s",
            names,
            proc.returncode,
            (proc.stderr or "").strip()[:200],
        )


def task_run_command(job_id: str, *, visible: bool = False) -> str:
    """The /TR string Task Scheduler stores for ``job_id``.

    Quoted so paths-with-spaces survive Task Scheduler's tokenisation
    when it splits the command into argv to run. A ``visible`` job runs
    under ``python.exe`` (console window in the logged-on session); every
    other job stays on the silent ``pythonw.exe``.
    """
    interpreter, arguments = task_action(job_id, visible=visible)
    return f'"{interpreter}" {arguments}'


def task_action(job_id: str, *, visible: bool = False) -> Tuple[str, str]:
    """``(program, arguments)`` an entry for ``job_id`` runs.

    The one definition both registration routes write and
    :mod:`src.jobs.schedule.task_targets` compares a registered entry against.
    """
    return launcher_python(visible=visible), f'"{launcher_py()}" run-job {job_id}'


def task_names_for(job: Job) -> List[str]:
    """The Task Scheduler task names ``job`` materialises into (full paths of
    :func:`~src.jobs.registry.naming.entry_names`).
    """
    return [TASK_FOLDER_PREFIX + name for name in entry_names(job.id, job.schedule)]


def _once_task_xml(job: Job) -> str:
    """The ``schtasks /Create /XML`` definition of a ``once`` job's entry.

    ``/SC ONCE /SD`` is read in the account's short date pattern. On a
    ``dd/MM/yyyy`` PC, ``/SD 2035/03/25`` and ``/SD 2035-03-25`` fail with
    ``ERROR: Invalid Start Date (Date should be in "dd/mm/yyyy" format).`` and
    ``/SD 03/25/2035`` with ``ERROR: Incorrect Start Date.``. ``StartBoundary``
    is ISO by schema, so no PC setting reads it, and it carries no UTC offset,
    so the trigger follows the wall clock. Principal and settings are left out
    to get the defaults a ``/Create`` from switches applies.
    """
    interpreter, arguments = task_action(job.id, visible=job.visible)
    return (
        '<?xml version="1.0" encoding="UTF-16"?>'
        '<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">'
        "<Triggers><TimeTrigger>"
        f"<StartBoundary>{job.schedule.at}:00</StartBoundary>"
        "</TimeTrigger></Triggers>"
        "<Actions><Exec>"
        f"<Command>{escape(interpreter)}</Command>"
        f"<Arguments>{escape(arguments)}</Arguments>"
        "</Exec></Actions>"
        "</Task>"
    )


@contextmanager
def _entry_definitions(job: Job) -> Iterator[List[List[str]]]:
    """What follows ``/TN <name>`` in ``schtasks /Create``, one list per entry.

    A ``once`` job's XML file exists only inside the ``with`` block.
    """
    if job.schedule.type == "once":
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "task.xml"
            # runtime-write-exempt: a file in the system temp dir, removed with the block
            path.write_text(_once_task_xml(job), encoding="utf-16")
            yield [["/XML", str(path)]]
        return
    command = task_run_command(job.id, visible=job.visible)
    yield [["/TR", command] + part for part in schedule_argv_parts(job.schedule)]


def schedule_argv_parts(sched: Schedule) -> List[List[str]]:
    """The ``/SC …`` portion(s) of ``schtasks /Create`` — one per task.

    One inner list for everything but ``daily_times``, which returns N (one
    per HH:MM). Empty for ``none``, and for ``once``, which has no ``/SC``
    form here (:func:`_once_task_xml`).
    """
    if sched.type == "none":
        return []
    if sched.type == "minutes":
        return [["/SC", "MINUTE", "/MO", str(sched.every)]]
    if sched.type == "hourly":
        return [["/SC", "HOURLY", "/MO", str(sched.every)]]
    if sched.type == "daily":
        return [["/SC", "DAILY", "/ST", str(sched.at)]]
    if sched.type == "daily_times" and isinstance(sched.at, list):
        return [["/SC", "DAILY", "/ST", str(t)] for t in sched.at]
    if sched.type == "weekly":
        return [["/SC", "WEEKLY", "/D", str(sched.day), "/ST", str(sched.at)]]
    if sched.type == "monthly":
        return [[
            "/SC", "MONTHLY", "/MO", "FIRST",
            "/D", str(sched.day), "/ST", str(sched.at),
        ]]
    return []


# ----------------------------------------------------------- start


def start_task(
    name: str,
    runner: Optional[Callable[[List[str]], subprocess.CompletedProcess]] = None,
) -> Tuple[Optional[bool], str]:
    """Start the registered task ``name`` under its own principal.

    ``(True, "")`` when Task Scheduler accepted the start, ``(False, why)``
    when it refused, ``(None, why)`` when the call timed out and the start is
    not confirmed either way.
    """
    proc = (runner or _run_schtasks)(["schtasks", "/Run", "/TN", name])
    if proc.returncode == 0:
        return True, ""
    reason = (proc.stderr or "").strip()[:200] or f"schtasks rc={proc.returncode}"
    return (None if proc.returncode == SCHTASKS_TIMEOUT_RC else False), reason


# ----------------------------------------------------------- sync API


def list_known_tasks(
    runner: Optional[Callable[[List[str]], subprocess.CompletedProcess]] = None,
) -> Optional[List[str]]:
    """All task names currently under ``\\AppLauncher\\``.

    ``None`` when the query itself failed (Task Scheduler service down, no
    permission) — distinct from ``[]`` ("the query worked and there really
    are no AppLauncher tasks"). :func:`delete_schtasks` needs that
    distinction to choose its blind-delete fallback on a real failure
    rather than on an empty-but-successful query (same shape as
    :func:`_bulk_records`).
    """
    runner = runner or _run_schtasks
    proc = runner(["schtasks", "/Query", "/FO", "CSV", "/NH"])
    if proc.returncode != 0 or not proc.stdout:
        # Silence here is what let a dead query hide for weeks: every consumer
        # degrades politely to "unknown"/blank, so a dead query looks like a
        # quiet system. Say so once, with the two facts needed to diagnose it.
        logger.warning(
            "⚠️  schtasks query failed (rc=%s, stdout=%d chars) — falling "
            "back to blind delete: %s",
            proc.returncode,
            len(proc.stdout or ""),
            (proc.stderr or "").strip()[:200] or "<no stderr>",
        )
        return None
    names: List[str] = []
    for line in proc.stdout.splitlines():
        line = line.strip()
        if not line:
            continue
        # CSV first column = TaskName, optionally quoted.
        first = line.split(",", 1)[0].strip().strip('"')
        if first.startswith(TASK_FOLDER_PREFIX):
            names.append(first)
    return names


def _own_task_names(
    job_id: str, names: Iterable[str], other_job_ids: Container[str] = ()
) -> List[str]:
    """Those of ``names`` that are ``job_id``'s: the bare entry and its numbered slots.

    A shared prefix is not ownership. ``<id>-retry`` is another Job's entry, and
    so is ``<id>-2`` when a Job carries that id, which is how
    :func:`~src.jobs.registry.config.make_job_id` suffixes a duplicate name.
    """
    base = TASK_FOLDER_PREFIX + job_id
    slot = re.compile(re.escape(base) + r"-\d+")
    return [
        name
        for name in names
        if name == base
        or (slot.fullmatch(name) and name[len(TASK_FOLDER_PREFIX):] not in other_job_ids)
    ]


def delete_schtasks(
    job_id: str,
    runner: Optional[Callable[[List[str]], subprocess.CompletedProcess]] = None,
    *,
    keep: Container[str] = (),
) -> List[str]:
    """Delete ``\\AppLauncher\\<job_id>`` and its ``-N`` slots, never another Job's.

    Tries a directed query first; on query failure, falls back to a
    blind delete of the bare name plus ``-1..-N`` so a transient query
    failure can't leave stale tasks behind. Names in ``keep`` are left
    alone. Returns the list of task names actually deleted; each one is
    logged.
    """
    runner = runner or _run_schtasks
    candidates = list_known_tasks(runner=runner)
    listed = candidates is not None
    if candidates is None:
        # Blind fallback — covers the bare task + every daily_times slot.
        base = TASK_FOLDER_PREFIX + job_id
        candidates = [base] + [
            f"{base}-{i}" for i in range(1, _MAX_DAILY_TIMES_VARIANTS + 1)
        ]
    other_ids = {job.id for job in load_jobs().jobs} - {job_id}
    deleted: List[str] = []
    for name in _own_task_names(job_id, candidates, other_ids):
        if name in keep:
            continue
        proc = runner(["schtasks", "/Delete", "/F", "/TN", name])
        if proc.returncode == 0:
            deleted.append(name)
            logger.info("🗑️  Task Scheduler entry removed: %s (job %s)", name, job_id)
        elif listed:
            # A blind delete misses names that never existed; a listed one should not.
            logger.warning(
                "⚠️  schtasks delete failed for %s: rc=%s stderr=%r",
                name, proc.returncode, proc.stderr,
            )
    invalidate_next_run_cache()
    return deleted


def _create_entries(
    job: Job,
    names: List[str],
    definitions: List[List[str]],
    removed: List[str],
    runner: Callable[[List[str]], subprocess.CompletedProcess],
) -> List[str]:
    """``schtasks /Create`` one entry per slot; the names that were created."""
    created: List[str] = []
    for name, definition in zip(names, definitions):
        proc = runner(["schtasks", "/Create", "/F", "/TN", name] + definition)
        if proc.returncode == 0:
            created.append(name)
            logger.info(
                "✅ Task Scheduler entry %s: %s (job %s, %s)",
                "replaced" if name in removed else "created",
                name, job.id, job.schedule.chip(),
            )
        else:
            logger.warning(
                f"⚠️  schtasks create failed for {name}: "
                f"rc={proc.returncode} stderr={proc.stderr!r}"
            )
    return created


def _hand_registered(
    job: Job, runner: Callable[[List[str]], subprocess.CompletedProcess]
) -> List[str]:
    """The entries of an ``elevated`` job that a save must leave alone.

    Only an already-elevated shell can recreate one, so a scheduled name is
    removed only when its entry is established as un-elevated (left over from
    before the job was). With no schedule there is nothing to recreate.
    """
    if job.schedule.type == "none":
        return []
    # Local import: src.jobs.schedule.schtasks_xml imports this module.
    from src.jobs.schedule.schtasks_xml import registered_task_elevations

    invalidate_next_run_cache()
    elevations = registered_task_elevations(runner)
    names = task_names_for(job)
    if elevations is None:
        logger.warning(
            "⚠️  could not read job %s's entries — left untouched: %s", job.id, names
        )
        return names
    kept = [name for name in names if elevations.get(name, True)]
    for name in kept:
        if name in elevations:
            logger.info(
                "🔒 Task Scheduler entry kept: %s (job %s is elevated; only an "
                "elevated shell can register it)",
                name, job.id,
            )
    return kept


def sync_schtasks(
    job: Job,
    runner: Optional[Callable[[List[str]], subprocess.CompletedProcess]] = None,
) -> List[str]:
    """Re-create the Task Scheduler entries for ``job`` from its schedule.

    Deletes this job's own entries first (:func:`delete_schtasks`), then
    creates one task per schedule slot. Every created task then gets
    its on-battery power policy flipped off Windows' restrictive defaults
    (:func:`_apply_power_policy`) — otherwise a real mains loss
    would let Task Scheduler terminate the running job, which this
    UPS-backed host is exposed to about monthly. Returns the list of task
    names created (empty for ``schedule.type == "none"`` after the
    pre-existing tasks are deleted).

    That power policy is the *only* schtasks default this function corrects.
    The principal is still whatever ``schtasks /Create`` defaults to —
    ``LogonType=InteractiveToken``, i.e. "run only when the user is logged
    on" — so every task created here silently does nothing while the machine
    sits logged out. If a scheduled job is missing runs, look
    there before looking at power.

    ``job.session_less`` jobs are the opt-out from that default, and are
    **never touched at all** — no create, no delete. An S4U
    principal cannot be registered from this non-elevated process by any
    route (measured: ``/RU``+``/RP``, a direct S4U registration, and
    the create-then-``Set-ScheduledTask`` patch that works for *Settings* all
    return ``Access is denied``), so the entry is hand-registered from an
    elevated shell — see :mod:`src.jobs.schedule.session_less_registration`. Deleting is skipped
    too, and that is the deliberate difference from the ``elevated``
    carve-out below: a delete here would succeed, destroy an entry this
    process can never recreate, and silently kill the job. The cost of not
    deleting is a stale interactive entry surviving a schedule edit, which
    :mod:`src.jobs.schedule.coverage` reports loudly (``principal_interactive`` for a
    task still registered ``Interactive only``, plus the pre-existing
    missed-fire half for the slot that moved) instead of destroying state to
    stay tidy.

    ``job.elevated`` jobs are never created here: their real
    ``/RL HIGHEST`` entry can only be registered by an already-elevated
    caller, which this webapp process never is, and a non-elevated delete of
    it *succeeds* — so a save removes only what :func:`_hand_registered`
    does not claim. Registering and rescheduling it is a hand step from an
    elevated shell.
    """
    runner = runner or _run_schtasks
    if job.session_less:
        # Hands off entirely (see docstring) — this is checked before the
        # elevated branch so a job that is both keeps the safer rule.
        logger.info(
            "ℹ️  job %s is session_less — Task Scheduler entry left untouched "
            "(register it from an elevated shell; see session_less_registration)",
            job.id,
        )
        return []
    if job.elevated:
        # A stale un-elevated entry would keep firing, so it still goes; the
        # hand-registered one stays (see docstring).
        delete_schtasks(job.id, runner=runner, keep=_hand_registered(job, runner))
        return []
    removed = delete_schtasks(job.id, runner=runner)
    if job.schedule.type == "none":
        return []
    names = task_names_for(job)
    with _entry_definitions(job) as definitions:
        if len(names) != len(definitions):
            # Defensive — task_names_for and _entry_definitions must agree.
            logger.error(
                f"❌ schedule fan-out mismatch for job {job.id}: "
                f"names={names!r} definitions={definitions!r}"
            )
            return []
        created = _create_entries(job, names, definitions, removed, runner)
    _apply_power_policy(created, runner=runner)
    invalidate_next_run_cache()
    return created


_TASK_NAME_RE = re.compile(
    r"^TaskName:\s*(.+?)\s*$", re.IGNORECASE | re.MULTILINE
)

# schtasks renders the enabled/disabled fact under two different keys
# depending on Windows build: the explicit "Scheduled Task State" and the
# coarser "Status" (Ready / Running / Disabled / Could not start). Both are
# read; neither present leaves the fact *unknown* rather than assuming
# enabled-or-disabled either way (see `_parse_bulk_records`).
_STATE_KEYS = ("Scheduled Task State", "Status")
_DISABLED_WORDS = {"DISABLED"}
_ENABLED_WORDS = {"ENABLED", "READY", "RUNNING", "QUEUED"}

# schtasks renders the principal's logon type as "Logon Mode": "Interactive
# only" for the InteractiveToken default (session-bound — the whole
# defect), and a value containing "Background" for the S4U / stored-password
# principals that also run with no session. Matched by substring, and
# anything else leaves the fact *unknown* rather than guessing — a localised
# Windows renders these strings translated, and "we could not read the
# principal" must never be folded into either answer.
_LOGON_MODE_KEY = "Logon Mode"
_LOGON_MODE_BACKGROUND = "BACKGROUND"
_LOGON_MODE_INTERACTIVE_ONLY = "INTERACTIVE ONLY"


def _parse_bulk_records(stdout: str) -> Dict[str, Dict[str, Any]]:
    """Parse ``schtasks /Query /FO LIST /V`` into ``{task_name: record}``.

    Each task record is a block of ``Key: Value`` lines separated from
    the next by blank line(s). We walk records, pluck the first
    ``TaskName:`` we find plus the fields we care about, and keep only
    entries under ``\\AppLauncher\\`` so foreign tasks never leak into the
    cache.

    Each value is ``{"next_run": Optional[str], "enabled": Optional[bool]}``:

    * ``next_run`` — the raw schtasks string, or ``None`` when it renders
      ``N/A`` / ``Disabled`` / is absent.
    * ``background_capable`` — ``True`` when the task's principal can run
      with no logged-on session ("Logon Mode" mentions Background, i.e. S4U
      or a stored password), ``False`` for "Interactive only", and ``None``
      when the field is absent or unrecognised. This is the fact the S4U check
      turns on, and it is the same tri-state discipline as ``enabled``.
    * ``enabled`` — ``True``/``False`` when schtasks states it, and
      ``None`` when *neither* state key is present in the record. A
      registered-but-unreadable task is deliberately not collapsed into
      "disabled": an unestablished fact gets its own value, never the
      failing one (global CLAUDE.md "Verify before declaring done").
    """
    out: Dict[str, Dict[str, Any]] = {}
    block: Dict[str, str] = {}

    def commit(b: Dict[str, str]) -> None:
        name = b.get("TaskName", "").strip()
        if not name.startswith(TASK_FOLDER_PREFIX):
            return
        next_run = b.get("Next Run Time", "").strip()
        # schtasks renders missing / disabled as "N/A" or "Disabled" —
        # both collapse to None at the UI layer.
        if not next_run or next_run.upper() in {"N/A", "DISABLED"}:
            resolved_next: Optional[str] = None
        else:
            resolved_next = next_run
        enabled: Optional[bool] = None
        for key in _STATE_KEYS:
            word = b.get(key, "").strip().upper()
            if not word:
                continue
            if word in _DISABLED_WORDS:
                enabled = False
                break
            if word in _ENABLED_WORDS:
                enabled = True
                break
        mode = b.get(_LOGON_MODE_KEY, "").strip().upper()
        background_capable: Optional[bool] = None
        if _LOGON_MODE_BACKGROUND in mode:
            background_capable = True
        elif _LOGON_MODE_INTERACTIVE_ONLY in mode:
            background_capable = False
        out[name] = {
            "next_run": resolved_next,
            "enabled": enabled,
            "background_capable": background_capable,
        }

    for raw in stdout.splitlines():
        line = raw.rstrip()
        if not line:
            if block:
                commit(block)
                block = {}
            continue
        # New TaskName line ends the previous record (schtasks LIST output
        # has no consistent blank-line separator on all locales).
        m = _TASK_NAME_RE.match(line)
        if m and block.get("TaskName"):
            commit(block)
            block = {}
        if ":" in line:
            key, _, value = line.partition(":")
            block[key.strip()] = value.strip()
    if block:
        commit(block)
    return out


def _project(
    snapshot: Dict[str, Dict[str, Any]], key: str
) -> Dict[str, Any]:
    """``{task_name: record[key]}`` view of a bulk records/snapshot map.

    Single projection helper for the three ``{task_name: <field>}`` views
    derived from the same bulk snapshot (:func:`_cached_bulk_next_runs`,
    :func:`registered_task_states`, :func:`registered_task_principals`) —
    keeps the field lookup in one place instead of re-inlining the same
    dict comprehension three times.
    """
    return {name: record.get(key) for name, record in snapshot.items()}


def _bulk_records(
    runner: Optional[Callable[[List[str]], subprocess.CompletedProcess]] = None,
) -> Optional[Dict[str, Dict[str, Any]]]:
    """One ``schtasks /Query /FO LIST /V`` covering every AppLauncher task.

    ``None`` when the query itself failed — distinct from ``{}`` ("the
    query worked and there are no AppLauncher tasks"). The coverage check
    (:mod:`src.jobs.schedule.coverage`) needs that distinction: without it, one
    failed query would flag every scheduled job as missing its task.

    Asks for the ``\\AppLauncher\\`` folder first: the unscoped
    query dumps every task on the machine, measured at 1.74 s and 466 KB
    against 0.14 s and 36 KB for the folder, with an identical parsed map.
    The jobs tick re-runs it every ~24 s while the Board or Jobs tab polls.
    A folder that does not exist yet is an error to ``schtasks`` ("cannot
    find the file specified"), not an empty answer, so any failure of the
    scoped query falls back to the full one, which keeps ``{}`` meaning
    "no tasks" and ``None`` meaning "query failed".
    """
    runner = runner or _run_schtasks
    scoped = runner(["schtasks", "/Query", "/TN", TASK_FOLDER_PREFIX, "/FO", "LIST", "/V"])
    if scoped.returncode == 0 and scoped.stdout:
        return _parse_bulk_records(scoped.stdout)
    proc = runner(["schtasks", "/Query", "/FO", "LIST", "/V"])
    if proc.returncode != 0 or not proc.stdout:
        # Silence here is what let a dead query hide for weeks: every consumer
        # degrades politely to "unknown"/blank, so a dead query looks like a
        # quiet system. Say so once, with the two facts needed to diagnose it.
        logger.warning(
            "⚠️  schtasks bulk query failed (rc=%s, stdout=%d chars) — "
            "next-run and coverage will report unknown: %s",
            proc.returncode,
            len(proc.stdout or ""),
            (proc.stderr or "").strip()[:200] or "<no stderr>",
        )
        return None
    return _parse_bulk_records(proc.stdout)


def _cached_bulk_records(
    runner: Optional[Callable[[List[str]], subprocess.CompletedProcess]] = None,
    *,
    max_age: Optional[float] = None,
) -> Optional[Dict[str, Dict[str, Any]]]:
    """Return the bulk record map, refreshing the cache on TTL miss.

    ``max_age`` refreshes earlier than the TTL: the jobs snapshot tick
    warms it before it expires, so a poll never pays the query.
    """
    global _next_run_cache
    now = time.monotonic()
    limit = _NEXT_RUN_TTL_SECONDS if max_age is None else max_age
    with _next_run_lock:
        if _next_run_cache is not None:
            ts, snapshot = _next_run_cache
            if now - ts < limit:
                return snapshot
        fresh = _bulk_records(runner=runner)
        _next_run_cache = (now, fresh)
        return fresh


def warm_bulk_records(ahead_seconds: float) -> None:
    """Refresh the bulk ``schtasks`` cache if it expires within ``ahead_seconds``."""
    _cached_bulk_records(max_age=max(0.0, _NEXT_RUN_TTL_SECONDS - ahead_seconds))


def _cached_bulk_next_runs(
    runner: Optional[Callable[[List[str]], subprocess.CompletedProcess]] = None,
) -> Dict[str, Optional[str]]:
    """``{task_name: next_run}`` view of the cached bulk snapshot."""
    snapshot = _cached_bulk_records(runner=runner)
    if snapshot is None:
        return {}
    return _project(snapshot, "next_run")


def registered_task_states(
    runner: Optional[Callable[[List[str]], subprocess.CompletedProcess]] = None,
) -> Optional[Dict[str, Optional[bool]]]:
    """``{task_name: enabled}`` for every ``\\AppLauncher\\`` task.

    Backed by the same 30 s cached bulk query the "next run" column uses,
    so the coverage check costs no extra ``schtasks`` shell-out on top of
    what an ``/api/jobs`` poll already pays for. Returns ``None`` when the
    query failed — callers must treat that as *unknown*, never as "no
    tasks registered".
    """
    snapshot = _cached_bulk_records(runner=runner)
    if snapshot is None:
        return None
    return _project(snapshot, "enabled")


def registered_task_principals(
    runner: Optional[Callable[[List[str]], subprocess.CompletedProcess]] = None,
) -> Optional[Dict[str, Optional[bool]]]:
    """``{task_name: background_capable}`` for every ``\\AppLauncher\\`` task.

    ``True`` = the registered principal runs with no logged-on session (S4U
    or stored password), ``False`` = ``Interactive only``, per-task ``None``
    = registered but the principal could not be read. The whole map is
    ``None`` when the query failed — same contract as
    :func:`registered_task_states`, and served off the same 30 s cached bulk
    query, so the S4U check costs no extra shell-out.
    """
    snapshot = _cached_bulk_records(runner=runner)
    if snapshot is None:
        return None
    return _project(snapshot, "background_capable")


def invalidate_next_run_cache() -> None:
    """Drop the cached schtasks snapshot.

    Called after ``sync_schtasks`` / ``delete_schtasks`` so a Task
    Scheduler edit shows up on the next ``/api/jobs`` poll instead of
    waiting out the TTL. The derived missed-fire/coverage cache
    (:mod:`src.jobs.schedule.coverage`) is dropped with it — it reads this same
    snapshot, so a stale one would keep a just-fixed job flagged.
    """
    global _next_run_cache
    with _next_run_lock:
        _next_run_cache = None
    # Local import breaks the src.jobs.schedule.coverage -> src.jobs.schedule.schtasks module
    # cycle, same pattern as src.jobs.run.reap's local src.jobs.run.queue import.
    from src.jobs.schedule.coverage import invalidate_coverage_cache
    from src.jobs.schedule.schtasks_xml import invalidate_task_xml_cache

    invalidate_task_xml_cache()
    invalidate_coverage_cache()


def query_next_run(
    job_id: str,
    runner: Optional[Callable[[List[str]], subprocess.CompletedProcess]] = None,
) -> Optional[str]:
    """Best-effort: the earliest 'Next Run Time' across this job's tasks.

    Backed by a 30 s process-local cache of one bulk ``schtasks /Query``
    call (see :func:`_cached_bulk_next_runs`). Returns ``None`` when no
    task exists, the field is ``N/A``, or the query failed entirely. The
    string is the raw schtasks rendering — the UI is responsible for
    localisation tidying.
    """
    snapshot = _cached_bulk_next_runs(runner=runner)
    # Sort lexicographically — schtasks renders the locale-default
    # date/time string, so this is a best-effort "earliest". UI shows the
    # picked string verbatim either way.
    candidates = sorted(
        next_run
        for name in _own_task_names(job_id, snapshot)
        if (next_run := snapshot[name])
    )
    return candidates[0] if candidates else None

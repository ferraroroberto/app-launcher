"""The elevated PowerShell that registers a ``session_less`` job's entries.

Text generation only: the webapp process cannot register an S4U principal, so
the operator pastes what :func:`registration_script` returns into an elevated
shell. Entry names, the action and quoting come from :mod:`src.jobs.schtasks`,
which owns every call this process does make to Task Scheduler.
"""

from __future__ import annotations

from typing import List, Optional

from src.jobs.config import Job, Schedule
from src.jobs.schtasks import (
    TASK_FOLDER_PREFIX,
    _ps_quote,
    task_action,
    task_names_for,
)

#: ``schtasks`` speaks three-letter days; ``New-ScheduledTaskTrigger`` wants
#: the full ``DayOfWeek`` name. Same closed set as
#: :data:`~src.jobs.config_models.WEEKLY_DAYS`.
_PS_WEEKDAYS = {
    "MON": "Monday",
    "TUE": "Tuesday",
    "WED": "Wednesday",
    "THU": "Thursday",
    "FRI": "Friday",
    "SAT": "Saturday",
    "SUN": "Sunday",
}


#: ``New-ScheduledTaskTrigger`` stamps ``StartBoundary`` as an absolute instant
#: (``…Z`` or ``…+01:00``), and Task Scheduler honours that instant, so the
#: task keeps firing at the UTC hour it was registered under when daylight
#: saving flips. Re-rendering the same instant as an offset-free local string
#: makes the trigger follow the wall clock, like a ``schtasks /Create`` task.
#: Applies to every schedule shape and leaves ``Repetition`` untouched.
_PS_LOCAL_START_BOUNDARY = (
    "$trigger.StartBoundary = ([datetime]$trigger.StartBoundary).ToString("
    "'yyyy-MM-ddTHH:mm:ss', [Globalization.CultureInfo]::InvariantCulture)"
)


def _ps_trigger_exprs(sched: Schedule) -> List[str]:
    """``New-ScheduledTaskTrigger`` expressions — one per task in
    :func:`task_names_for` order.

    The PowerShell counterpart of :func:`schedule_argv_parts`, and it fans
    out identically: ``daily_times`` yields one expression per ``HH:MM`` so
    the hand-registered entries carry the *same* ``…-1``/``…-2`` names the
    rest of this module (and the coverage check) expects. Collapsing them
    into one multi-trigger task would register a working schedule that
    :mod:`src.jobs.coverage` then reports as N-1 missing entries.
    """
    if sched.type == "minutes":
        return [
            "New-ScheduledTaskTrigger -Once -At (Get-Date) "
            f"-RepetitionInterval (New-TimeSpan -Minutes {sched.every})"
        ]
    if sched.type == "hourly":
        return [
            "New-ScheduledTaskTrigger -Once -At (Get-Date) "
            f"-RepetitionInterval (New-TimeSpan -Hours {sched.every})"
        ]
    if sched.type == "daily":
        return [f"New-ScheduledTaskTrigger -Daily -At '{_ps_quote(str(sched.at))}'"]
    if sched.type == "daily_times" and isinstance(sched.at, list):
        return [
            f"New-ScheduledTaskTrigger -Daily -At '{_ps_quote(str(t))}'"
            for t in sched.at
        ]
    if sched.type == "weekly":
        day = _PS_WEEKDAYS.get(str(sched.day or "").upper())
        if day is None:
            return []
        return [
            f"New-ScheduledTaskTrigger -Weekly -DaysOfWeek {day} "
            f"-At '{_ps_quote(str(sched.at))}'"
        ]
    if sched.type == "once" and isinstance(sched.at, str):
        return [
            "New-ScheduledTaskTrigger -Once -At "
            f"(Get-Date '{_ps_quote(sched.at)}')"
        ]
    return []


def registration_script(job: Job) -> Optional[str]:
    """The elevated PowerShell that registers ``job``'s session-less entries.

    ``None`` when there is nothing to register — no active schedule, or a
    schedule shape with no trigger mapping. Returns a paste-ready block for
    an **elevated** shell; this process cannot run it itself (that is the
    whole reason ``session_less`` is externally managed — see
    :func:`sync_schtasks`).

    The principal is ``-LogonType S4U``: "run whether the user is logged on
    or not" *without* storing a password. A probe measured a real S4U
    token on this host against the things these jobs actually need — same
    SID, ``SessionId=0``, both backup destinations writable, the loopback
    hub and outbound HTTPS reachable, ``gh``'s Credential-Manager token
    still resolving, and headless ``claude -p`` working — 12/12, so S4U is
    capable here and the password-storing ``/RP`` route is not needed.
    ``$env:USERDOMAIN\\$env:USERNAME`` is resolved by the script at run time
    rather than baked in, so the emitted text carries no machine identity.

    Settings mirror what :func:`_apply_power_policy` applies to every
    normally-synced task, because ``Register-ScheduledTask``
    replaces the whole settings object rather than merging into it — a
    hand-registered entry that omitted them would silently inherit Windows'
    restrictive on-battery defaults on a UPS-backed host.
    """
    triggers = _ps_trigger_exprs(job.schedule)
    names = task_names_for(job)
    if not triggers or len(triggers) != len(names):
        return None
    # session_less forbids `visible` (validate_principal_shape), so the
    # interpreter is always the windowless one — spelled out rather than
    # passed through so a future `visible` regression can't quietly emit a
    # console-window task that has no desktop to render on.
    interpreter, arguments = task_action(job.id, visible=False)
    run_level =" -RunLevel Highest" if job.elevated else ""
    # Deliberately ASCII-only: this text is meant to be pasted into a
    # PowerShell console or saved as a .ps1, and Windows PowerShell 5.1
    # mis-parses non-ASCII in an ANSI-saved script file.
    lines = [
        f"# app-launcher issue #757 - register job '{job.id}' to run without a",
        "# logged-on session (S4U). Run from an ELEVATED PowerShell; this",
        "# webapp process cannot register an S4U principal itself.",
        "$ErrorActionPreference = 'Stop'",
        "$user = \"$env:USERDOMAIN\\$env:USERNAME\"",
        (
            "$action = New-ScheduledTaskAction "
            f"-Execute '{_ps_quote(interpreter)}' "
            f"-Argument '{_ps_quote(arguments)}'"
        ),
        (
            "$principal = New-ScheduledTaskPrincipal -UserId $user "
            f"-LogonType S4U{run_level}"
        ),
        (
            "$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries "
            "-DontStopIfGoingOnBatteries -StartWhenAvailable"
        ),
    ]
    for name, trigger in zip(names, triggers):
        task_name = name[len(TASK_FOLDER_PREFIX):]
        lines.extend(
            [
                f"$trigger = {trigger}",
                _PS_LOCAL_START_BOUNDARY,
                "Register-ScheduledTask "
                f"-TaskPath '{_ps_quote(TASK_FOLDER_PREFIX)}' "
                f"-TaskName '{_ps_quote(task_name)}' "
                "-Action $action -Trigger $trigger "
                "-Principal $principal -Settings $settings -Force | Out-Null",
            ]
        )
    return "\n".join(lines)

"""The elevated PowerShell that registers a ``session_less`` job's entries.

Text generation only: the webapp process cannot register an S4U principal, so
the operator pastes what :func:`registration_script` returns into an elevated
shell. Entry names, the action and quoting come from :mod:`src.jobs.schedule.schtasks`,
which owns every call this process does make to Task Scheduler.
"""

from __future__ import annotations

from typing import List, Optional
from xml.sax.saxutils import escape

from src.jobs.registry.config import Job, Schedule
from src.jobs.schedule.schtasks import (
    TASK_FOLDER_PREFIX,
    _ps_quote,
    task_action,
    task_names_for,
)

#: ``schtasks`` speaks three-letter days; ``New-ScheduledTaskTrigger`` and the
#: task XML want the full ``DayOfWeek`` name. Same closed set as
#: :data:`~src.jobs.registry.config_models.WEEKLY_DAYS`.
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
#: Applies to every cmdlet-built trigger and leaves ``Repetition`` untouched.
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
    :mod:`src.jobs.schedule.coverage` then reports as N-1 missing entries. ``monthly``
    has no cmdlet trigger: :func:`_ps_monthly_lines` registers it from XML.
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


_MONTHS = (
    "January", "February", "March", "April", "May", "June", "July",
    "August", "September", "October", "November", "December",
)


def _ps_monthly_lines(job: Job, task_name: str) -> Optional[List[str]]:
    """Register a ``monthly`` job's one entry from task XML.

    ``New-ScheduledTaskTrigger`` has no monthly shape, and
    ``Register-ScheduledTask`` refuses a client-built
    ``MSFT_TaskMonthlyDOWTrigger`` (``The parameter is incorrect``), so the
    whole definition is XML: action, principal, trigger and the same settings
    the cmdlet shapes carry. The start date and account are filled in at run
    time; the boundary has no UTC offset, so the trigger follows the wall
    clock. ``None`` for an unknown day.
    """
    day = _PS_WEEKDAYS.get(str(job.schedule.day or "").upper())
    if day is None:
        return None
    interpreter, arguments = task_action(job.id, visible=False)
    run_level = "<RunLevel>HighestAvailable</RunLevel>" if job.elevated else ""
    months = "".join(f"<{month} />" for month in _MONTHS)
    return [
        "$xml = @'",
        '<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">',
        "<Triggers><CalendarTrigger>",
        f"<StartBoundary>__DATE__T{job.schedule.at}:00</StartBoundary>",
        "<ScheduleByMonthDayOfWeek>",
        "<Weeks><Week>1</Week></Weeks>",
        f"<DaysOfWeek><{day} /></DaysOfWeek>",
        f"<Months>{months}</Months>",
        "</ScheduleByMonthDayOfWeek>",
        "</CalendarTrigger></Triggers>",
        '<Principals><Principal id="Author">',
        f"<UserId>__USER__</UserId><LogonType>S4U</LogonType>{run_level}",
        "</Principal></Principals>",
        "<Settings>",
        "<DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>",
        "<StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>",
        "<StartWhenAvailable>true</StartWhenAvailable>",
        "</Settings>",
        '<Actions Context="Author"><Exec>',
        f"<Command>{escape(interpreter)}</Command>",
        f"<Arguments>{escape(arguments)}</Arguments>",
        "</Exec></Actions>",
        "</Task>",
        "'@",
        "$xml = $xml.Replace('__USER__', [Security.SecurityElement]::Escape($user))",
        (
            "$xml = $xml.Replace('__DATE__', (Get-Date).ToString("
            "'yyyy-MM-dd', [Globalization.CultureInfo]::InvariantCulture))"
        ),
        (
            "Register-ScheduledTask "
            f"-TaskPath '{_ps_quote(TASK_FOLDER_PREFIX)}' "
            f"-TaskName '{_ps_quote(task_name)}' "
            "-Xml $xml -Force | Out-Null"
        ),
    ]


def _ps_cmdlet_lines(job: Job) -> Optional[List[str]]:
    """Register every other shape with the ``ScheduledTasks`` cmdlets;
    ``None`` when the schedule has no trigger mapping."""
    triggers = _ps_trigger_exprs(job.schedule)
    names = task_names_for(job)
    if not triggers or len(triggers) != len(names):
        return None
    # session_less forbids `visible` (validate_principal_shape), so the
    # interpreter is always the windowless one — spelled out rather than
    # passed through so a future `visible` regression can't quietly emit a
    # console-window task that has no desktop to render on.
    interpreter, arguments = task_action(job.id, visible=False)
    run_level = " -RunLevel Highest" if job.elevated else ""
    lines = [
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
    return lines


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
    if job.schedule.type == "monthly":
        body = _ps_monthly_lines(job, task_names_for(job)[0][len(TASK_FOLDER_PREFIX):])
    else:
        body = _ps_cmdlet_lines(job)
    if body is None:
        return None
    # Deliberately ASCII-only: this text is meant to be pasted into a
    # PowerShell console or saved as a .ps1, and Windows PowerShell 5.1
    # mis-parses non-ASCII in an ANSI-saved script file.
    header = [
        f"# app-launcher issue #757 - register job '{job.id}' to run without a",
        "# logged-on session (S4U). Run from an ELEVATED PowerShell; this",
        "# webapp process cannot register an S4U principal itself.",
        "$ErrorActionPreference = 'Stop'",
        "$user = \"$env:USERDOMAIN\\$env:USERNAME\"",
    ]
    return "\n".join(header + body)

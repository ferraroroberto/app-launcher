"""Does each Task Scheduler entry still run what the app would register today?

An entry the app does not re-sync (``session_less``, ``elevated``) keeps its
old command after the launcher or the checkout moves, and then fails on every
fire without leaving a run record. This compares the registered action with
:func:`src.jobs.schedule.schtasks.task_action` and sorts each entry into: runs a file
that is gone, runs another command, or could not be read.

Read-only: it reports, it never re-registers.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

from src.jobs.registry.config import Job
from src.jobs.schedule import schtasks

#: ``(command, arguments)`` per Exec action, keyed by task name.
TaskActions = Dict[str, Optional[List[Tuple[str, str]]]]

_TOKEN_RE = re.compile(r'"([^"]*)"|(\S+)')


@dataclass
class TargetCheck:
    """One job's entries, by what is wrong with what they run."""

    #: ``(task name, the file it runs that does not exist)``
    missing: List[Tuple[str, str]] = field(default_factory=list)
    #: ``(task name, the command line it runs)``
    stale: List[Tuple[str, str]] = field(default_factory=list)
    #: Why the check could not be established, one line per reason.
    unknown: List[str] = field(default_factory=list)


def _tokens(command: str, arguments: str) -> List[str]:
    return [command.strip().strip('"')] + [
        quoted or bare for quoted, bare in _TOKEN_RE.findall(arguments)
    ]


def _same(registered: str, expected: str) -> bool:
    """Equal text, or two spellings of one path (case, junction, mapped drive)."""
    if registered == expected:
        return True
    if not (os.path.isabs(registered) and os.path.isabs(expected)):
        return False
    return os.path.normcase(os.path.realpath(registered)) == os.path.normcase(
        os.path.realpath(expected)
    )


def _missing_file(tokens: List[str]) -> Tuple[Optional[str], bool]:
    """``(first file established gone, a file could not be checked)``.

    Only the program and the script it is handed are files; later tokens are
    arguments.
    """
    unreadable = False
    for token in tokens[:2]:
        # An undecodable character means this is not the real path, so its
        # absence on disk would prove nothing.
        if "�" in token or "?" in token:
            unreadable = True
            continue
        if not os.path.isabs(token):
            continue
        try:
            os.stat(token)
        except (FileNotFoundError, NotADirectoryError):
            return token, unreadable
        except (OSError, ValueError):
            unreadable = True
    return None, unreadable


def check_targets(
    job: Job,
    actions: Optional[TaskActions],
    task_states: Optional[Dict[str, Optional[bool]]],
    *,
    canonical: bool,
) -> TargetCheck:
    """Compare every entry of ``job`` with today's command.

    ``actions`` is ``None`` when the XML query failed. ``canonical`` says this
    checkout is the installed launcher: only then is its command the one the
    entries should run, so only then can a difference be called stale. A file
    that does not exist is a fact from any checkout. Entries the bulk query
    reports as not registered are the structural half's, and are skipped.
    """
    check = TargetCheck()
    if actions is None:
        check.unknown.append(
            "Task Scheduler actions unreadable — task target not established"
        )
        return check
    interpreter, arguments = schtasks.task_action(job.id, visible=job.visible and not job.session_less)
    expected = _tokens(interpreter, arguments)
    for name in schtasks.task_names_for(job):
        if task_states is not None and name not in task_states:
            continue
        registered = actions.get(name)
        if registered is None:
            check.unknown.append(f"{name}: action unreadable — task target not established")
            continue
        tokens = _tokens(*registered[0])
        gone, unreadable = _missing_file(tokens)
        if gone is not None:
            check.missing.append((name, gone))
            continue
        if unreadable:
            check.unknown.append(f"{name}: task target could not be checked on disk")
            continue
        matches = (
            len(registered) == 1
            and len(tokens) == len(expected)
            and all(map(_same, tokens, expected))
        )
        if matches:
            continue
        if canonical:
            check.stale.append((name, " ".join(registered[0])))
        else:
            check.unknown.append(
                f"{name}: differs from this checkout's command, and this "
                "checkout is not the installed launcher"
            )
    return check


def _remedy(job: Job) -> str:
    if job.session_less or job.elevated:
        return "re-register from an elevated shell"
    return "re-save the job to re-register it"


def detail_phrases(job: Job, check: TargetCheck) -> List[str]:
    """One phrase per problem, naming the entry and what it runs."""
    phrases = [
        f"{name} runs {path}, which does not exist; {_remedy(job)}"
        for name, path in check.missing
    ]
    phrases.extend(
        f"{name} runs {line}, not the command the app registers today; {_remedy(job)}"
        for name, line in check.stale
    )
    return phrases

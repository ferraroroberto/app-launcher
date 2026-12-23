"""Facts about ``\\AppLauncher\\`` tasks that only the XML dump carries.

``schtasks /Query /FO LIST /V`` omits ``StartBoundary`` and renders the action
as one lossy line, so this reads the ``/XML`` dump of the folder, which opens
each task with ``<!-- \\AppLauncher\\<id> -->``. Three facts come from it:

* **Offset pins.** A trigger whose ``StartBoundary`` ends in ``Z`` or
  ``±HH:MM`` is an absolute instant: Task Scheduler honours it, so the task
  runs an hour off the wall clock after every daylight-saving change.
* **Actions.** The command and arguments each entry runs.
* **Elevation.** Whether its principal runs with highest privileges.

Consumed by :mod:`src.jobs.schedule.coverage`; elevation by
:func:`src.jobs.schedule.schtasks.sync_schtasks`.
"""

from __future__ import annotations

import html
import logging
import re
import subprocess
import time
from threading import Lock
from typing import Callable, Dict, List, Optional, Set, Tuple

from src.jobs.schedule import schtasks

logger = logging.getLogger(__name__)

_XML_TASK_COMMENT_RE = re.compile(r"<!--\s*(\\AppLauncher\\.*?)\s*-->")
_XML_START_BOUNDARY_RE = re.compile(r"<StartBoundary>\s*([^<]*?)\s*</StartBoundary>")
_UTC_OFFSET_SUFFIX_RE = re.compile(r"(?:Z|[+-]\d{2}:\d{2})$")
_XML_HIGHEST_RE = re.compile(r"<RunLevel>\s*HighestAvailable\s*</RunLevel>")
_XML_EXEC_RE = re.compile(r"<Exec\b[^>]*>(.*?)</Exec>", re.DOTALL)
_XML_COMMAND_RE = re.compile(r"<Command>(.*?)</Command>", re.DOTALL)
_XML_ARGUMENTS_RE = re.compile(r"<Arguments>(.*?)</Arguments>", re.DOTALL)

# ``schtasks /Query /TN \AppLauncher\`` exits 1 with this text when the folder
# was never created, which is the normal state of a machine with no scheduled
# Jobs. Matched on the English message; another locale reports unknown.
_FOLDER_MISSING_RE = re.compile(r"cannot find the (?:file|path) specified", re.IGNORECASE)

_cache: Optional[Tuple[float, Optional[Dict[str, str]]]] = None
_lock = Lock()
# A dead query repeats every cache window; each distinct failure text is
# worth one warning per process.
_warned: Set[str] = set()


def _split_tasks(stdout: str) -> Dict[str, str]:
    """``{task_name: that task's XML}``."""
    # re.split with one group yields [preamble, name, body, name, body, ...].
    parts = _XML_TASK_COMMENT_RE.split(stdout)
    return dict(zip(parts[1::2], parts[2::2], strict=False))


def _offset_pinned(body: str) -> bool:
    return any(
        _UTC_OFFSET_SUFFIX_RE.search(boundary)
        for boundary in _XML_START_BOUNDARY_RE.findall(body)
    )


def _exec_actions(body: str) -> Optional[List[Tuple[str, str]]]:
    """``[(command, arguments)]``; ``None`` when no command can be read."""
    actions: List[Tuple[str, str]] = []
    for block in _XML_EXEC_RE.findall(body):
        command = _XML_COMMAND_RE.search(block)
        if command is None:
            return None
        arguments = _XML_ARGUMENTS_RE.search(block)
        actions.append((
            html.unescape(command.group(1).strip()),
            html.unescape(arguments.group(1).strip()) if arguments else "",
        ))
    return actions or None


def _task_bodies(
    runner: Optional[Callable[[List[str]], subprocess.CompletedProcess]] = None,
) -> Optional[Dict[str, str]]:
    """The folder dump split per task, cached for the bulk records' window.

    ``None`` when the query failed. A task folder that does not exist holds no
    tasks, so it is ``{}``.
    """
    global _cache
    now = time.monotonic()
    with _lock:
        if _cache is not None:
            ts, cached = _cache
            if now - ts < schtasks._NEXT_RUN_TTL_SECONDS:
                return cached
        # Looked up on the module at call time so tests that patch
        # ``schtasks._run_schtasks`` intercept this query too.
        proc = (runner or schtasks._run_schtasks)(
            ["schtasks", "/Query", "/TN", schtasks.TASK_FOLDER_PREFIX, "/XML"]
        )
        fresh: Optional[Dict[str, str]]
        stderr = (proc.stderr or "").strip()
        if proc.returncode != 0 and _FOLDER_MISSING_RE.search(stderr):
            fresh = {}
        elif proc.returncode != 0 or not proc.stdout:
            detail = stderr[:200] or "<no stderr>"
            if detail not in _warned:
                _warned.add(detail)
                logger.warning(
                    "⚠️  schtasks XML query failed (rc=%s) — pinned-offset and "
                    "task-action checks report unknown: %s",
                    proc.returncode,
                    detail,
                )
            fresh = None
        else:
            fresh = _split_tasks(proc.stdout)
        _cache = (now, fresh)
        return fresh


def registered_task_offset_pins(
    runner: Optional[Callable[[List[str]], subprocess.CompletedProcess]] = None,
) -> Optional[Dict[str, bool]]:
    """``{task_name: offset_pinned}`` for every ``\\AppLauncher\\`` task.

    ``None`` for the whole map = the query failed; callers treat that as
    *unknown*, never as "no pinned triggers".
    """
    bodies = _task_bodies(runner)
    if bodies is None:
        return None
    return {name: _offset_pinned(body) for name, body in bodies.items()}


def registered_task_actions(
    runner: Optional[Callable[[List[str]], subprocess.CompletedProcess]] = None,
) -> Optional[Dict[str, Optional[List[Tuple[str, str]]]]]:
    """``{task_name: [(command, arguments)]}`` for every ``\\AppLauncher\\`` task.

    Same contract as :func:`registered_task_offset_pins`, off the same cached
    query; a per-task ``None`` means that entry's action could not be read.
    """
    bodies = _task_bodies(runner)
    if bodies is None:
        return None
    return {name: _exec_actions(body) for name, body in bodies.items()}


def registered_task_elevations(
    runner: Optional[Callable[[List[str]], subprocess.CompletedProcess]] = None,
) -> Optional[Dict[str, bool]]:
    """``{task_name: registered to run with highest privileges}``.

    Same contract as :func:`registered_task_offset_pins`, off the same cached
    query: ``None`` = not established. An un-elevated principal carries no
    ``RunLevel`` element.
    """
    bodies = _task_bodies(runner)
    if bodies is None:
        return None
    return {name: bool(_XML_HIGHEST_RE.search(body)) for name, body in bodies.items()}


def invalidate_task_xml_cache() -> None:
    """Drop the cached XML snapshot; called with the bulk-record cache."""
    global _cache
    with _lock:
        _cache = None

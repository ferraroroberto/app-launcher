"""Job ids and the Task Scheduler entry names they claim.

A ``daily_times`` job's slots are ``<id>-<n>``, the same shape a duplicate job
name is suffixed with, so one job's slot can be another job's entry. This is
the one definition both the registry's refusal and the scheduler sync read.
"""

from __future__ import annotations

from typing import Callable, Iterable, List, Optional, Set, Tuple

from src.jobs.registry.config_models import Job, Schedule
from src.scanner import slugify


def make_job_id(
    name: str,
    existing_ids: Optional[List[str]] = None,
    *,
    clashes: Optional[Callable[[str], object]] = None,
) -> str:
    """Slugify ``name`` into a job id, suffixing past a taken id and past any
    candidate ``clashes`` is truthy for."""
    base = slugify(name) or "job"
    have = set(existing_ids or ())
    candidate, n = base, 1
    while candidate in have or (clashes is not None and clashes(candidate)):
        n += 1
        candidate = f"{base}-{n}"
    return candidate


def entry_names(job_id: str, schedule: Schedule) -> List[str]:
    """The Task Scheduler entry names (folder aside) ``schedule`` registers.

    ``daily_times`` is the only type with more than one: a numbered slot per time.
    """
    if schedule.type == "daily_times" and isinstance(schedule.at, list):
        return [f"{job_id}-{i}" for i in range(1, len(schedule.at) + 1)]
    return [job_id]


def _claimed_names(job_id: str, schedules: Iterable[Optional[Schedule]]) -> Set[str]:
    """Every entry name a job holds. The bare id counts with nothing registered
    under it, because saving or deleting that job removes an entry of that name.
    A paused schedule counts, because resume registers it again.
    """
    names = {job_id}
    for schedule in schedules:
        if schedule is not None:
            names.update(entry_names(job_id, schedule))
    return names


def find_entry_name_clash(
    job_id: str,
    schedules: Iterable[Optional[Schedule]],
    jobs: Iterable[Job],
) -> Optional[Tuple[str, Job]]:
    """``(name, other job)`` when a job with this id and these schedules would
    share an entry name with another of ``jobs``, else ``None``.
    """
    mine = _claimed_names(job_id, schedules)
    for other in jobs:
        if other.id == job_id:
            continue
        shared = mine & _claimed_names(other.id, (other.schedule, other.paused_schedule))
        if shared:
            return min(shared), other
    return None

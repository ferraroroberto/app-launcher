"""The package bumps landed between a red run and the last green one before it.

:mod:`src.chief.events.ci_failed` puts the answer on its event as
``package_bumps``. A plain run compares the two runs' commits. A Mac nightly
adopter red has no commit of the adopter's, so it takes the adopter's
default-branch commits between its last green job and the red one.
"""

from __future__ import annotations

import logging
import re
from typing import Any, Dict, List, Optional, Union

from src.clients import github as github_client

logger = logging.getLogger(__name__)

UNKNOWN = "unknown"
#: ``None`` is no bump, :data:`UNKNOWN` is not established.
Bumps = Union[None, str, List[Dict[str, str]]]

#: The title of the package sync's bump PR, with the squash merge's suffix.
_BUMP_TITLE = re.compile(
    r"^chore: bump (?P<package>[A-Za-z0-9_.@/-]+) to (?P<version>\d[0-9A-Za-z.+-]*)(?: \(#\d+\))?$"
)
#: Earlier nights read for an adopter's last green job, one ``gh`` call each.
_MAX_NIGHTS = 10


def _green_job_start(owner: str, repo: str, red: Dict[str, Any]) -> Optional[str]:
    """When ``repo``'s latest green nightly job before ``red`` started, else ``None``."""
    for run_id in (red.get("earlier_runs") or [])[:_MAX_NIGHTS]:
        for job in github_client.run_jobs(owner, red["host"], run_id):
            if job.get("name") == repo and job.get("conclusion") == "success":
                return job.get("started_at")
    return None


def _titles(owner: str, repo: str, red: Dict[str, Any]) -> Optional[List[str]]:
    """The commit titles since the last green run; ``None`` when it is not in view."""
    if red.get("host"):
        since, until = _green_job_start(owner, repo, red), red.get("started_at")
        if not (since and until):
            return None
        return github_client.commit_titles_in_window(owner, repo, since, until)
    base, head = red.get("green_sha"), red.get("head_sha")
    if not (base and head):
        return None
    if base == head:
        return []
    return github_client.commit_titles_between(owner, repo, base, head)


def since_green(owner: str, repo: str, red: Dict[str, Any]) -> Bumps:
    """Each package bumped since the last green run, at its newest version."""
    try:
        titles = _titles(owner, repo, red)
    except github_client.GhError as exc:
        logger.warning("⚠️ ci-failed: %s package bumps unread for run %s: %s", repo, red.get("run_id"), exc)
        return UNKNOWN
    if titles is None:
        logger.info("ℹ️ ci-failed: %s has no green run in view before run %s", repo, red.get("run_id"))
        return UNKNOWN
    versions = {m["package"]: m["version"] for m in map(_BUMP_TITLE.match, titles) if m}
    return [{"package": p, "version": v} for p, v in versions.items()] or None

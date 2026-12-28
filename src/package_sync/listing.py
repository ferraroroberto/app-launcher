"""The Packages card's payload: each pin against the latest release and the update bot's open PR.

A repo whose base is behind ``origin`` is read at ``origin``'s pin (:mod:`src.package_sync.origin`);
one already on the latest release there is ``stale``, not behind. Every fact that could not be established is ``unknown`` with its reason: a source that does
not answer never leaves a row "current", and a repo's pull request is "none" only when the
Board's GitHub cache is fresh, complete and covers that repo's owner.
"""

from __future__ import annotations

import logging
import re
import time
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from src.package_sync import journal
from src.package_sync.origin import listed_pin
from src.package_sync.pins import (
    PACKAGES,
    Package,
    SourceError,
    released_versions,
    version,
)
from src.package_sync.repos import PinnedRepo, pinned_repos
from src.scanner import github_repo_url, scan_project_dirs

logger = logging.getLogger(__name__)

#: How long a source's release list is reused; a manual refresh reads it again.
VERSIONS_TTL_S = 10 * 60
#: Past this age the GitHub cache no longer proves that a repo has no open PR.
PR_CACHE_MAX_AGE_S = 15 * 60

_versions_cache: Dict[Tuple[str, str], Tuple[float, List[str], str]] = {}


def rows(projects_dir: str, ignore: Sequence[str]) -> List[PinnedRepo]:
    """The pinning repos among the Projects card's folders.

    A linked worktree (``.git`` is a file there) is another checkout of a repo already
    listed, on a branch of its own, so it is left out.
    """
    projects = scan_project_dirs(Path(projects_dir), list(ignore))
    return pinned_repos([p for p in projects if (p.project_dir / ".git").is_dir()])


def _versions(package: Package, source: str, cwd: Path, refresh: bool) -> Tuple[List[str], str]:
    key = (package.name, source)
    hit = _versions_cache.get(key)
    if hit and not refresh and time.monotonic() - hit[0] < VERSIONS_TTL_S:
        return hit[1], hit[2]
    try:
        found, error = released_versions(package, source, cwd), ""
        if not found:
            error = "the package source lists no release"
    except SourceError as exc:
        found, error = [], str(exc)
        logger.warning("⚠️ packages: %s releases unreadable (%s)", package.name, exc)
    _versions_cache[key] = (time.monotonic(), found, error)
    return found, error


def clear_versions() -> None:
    """Forget the cached release lists, so the next read asks each source again."""
    _versions_cache.clear()


def state_of(pinned: str, latest: Optional[str]) -> Tuple[str, str]:
    """``(state, part)``: ``behind`` with its highest differing part, ``current`` or ``unknown``.

    A pin newer than every listed release is ``unknown``: the list does not account for it.
    """
    if latest is None:
        return "unknown", ""
    old, new = version(pinned), version(latest)
    if old == new:
        return "current", ""
    if old > new:
        return "unknown", ""
    return "behind", "major" if old[0] != new[0] else "minor" if old[1] != new[1] else "patch"


def _cache_gap(github: Dict[str, Any], pr_limit: int) -> str:
    """Why the cached PR list cannot prove that a PR does not exist; empty when it can."""
    stamp = github.get("fetched_at")
    if not stamp:
        return "GitHub has not been read yet"
    if github.get("error"):
        return "the last GitHub read failed"
    try:
        age = datetime.now(timezone.utc) - datetime.fromisoformat(str(stamp).replace("Z", "+00:00"))
    except ValueError:
        return "the GitHub read has no readable time"
    if age.total_seconds() > PR_CACHE_MAX_AGE_S:
        return "the last GitHub read is old"
    if len(github.get("prs") or []) >= pr_limit:
        return "GitHub returned a full page of pull requests, so some may be missing"
    return ""


def bump_pr(row: PinnedRepo, github: Dict[str, Any], owner: str, pr_limit: int) -> Dict[str, Any]:
    """The update bot's open PR for ``row``: ``open``, ``none`` or ``unknown`` with ``why``.

    A PR to a version the repo already pins, or is past, is superseded and does not count.
    """
    url = github_repo_url(row.path)
    if not url:
        return {"state": "unknown", "why": "no GitHub remote"}
    repo_owner, _, repo = url.removeprefix("https://github.com/").partition("/")
    if repo_owner.lower() != owner.lower():
        return {"state": "unknown", "why": "not one of the repos GitHub is read for"}
    title = re.compile(rf"chore: bump {re.escape(row.package.name)} to (\d+\.\d+\.\d+)")
    found = []
    for pr in github.get("prs") or []:
        match = title.fullmatch(str(pr.get("title") or ""))
        if match and str(pr.get("repo") or "").lower() == repo.lower() and version(match[1]) > version(row.pinned):
            found.append((version(match[1]), match[1], pr))
    if found:
        _, to, pr = max(found, key=lambda f: f[0])
        return {"state": "open", "number": pr.get("number"), "url": pr.get("url"), "to": to}
    gap = _cache_gap(github, pr_limit)
    return {"state": "unknown", "why": gap} if gap else {"state": "none"}


def listing(
    pinned: Sequence[PinnedRepo], cwd: Path, github: Dict[str, Any], owner: str, pr_limit: int, refresh: bool,
) -> Dict[str, Any]:
    """``{packages: [{name, latest, error, repos}], repos: [...], prs_read_at}``.

    Every known package has a line, one no project here pins included (``repos`` 0, its source
    not read): left out, a computer with older checkouts would seem not to know the package.
    """
    packages: Dict[Tuple[str, str], Dict[str, Any]] = {}
    repos = []
    entries = journal.read()
    for row in pinned:
        found, error = _versions(row.package, row.source, cwd, refresh)
        latest = found[-1] if found else None
        line = packages.setdefault((row.package.name, row.source),
                                   {"name": row.package.name, "latest": latest, "error": error or None, "repos": 0})
        line["repos"] += 1
        pin, local_pin = listed_pin(row)
        row = replace(row, pinned=pin)
        state, part = state_of(pin, latest)
        if local_pin and state == "current":
            state = "stale"  # nothing to move: only this checkout is behind
        repos.append({
            "id": row.id, "name": row.name, "package": row.package.name, "pinned": row.pinned,
            "local_pinned": local_pin, "latest": latest, "state": state, "part": part,
            "settings_error": row.settings.error or None,
            "pr": bump_pr(row, github, owner, pr_limit), "source_error": error or None,
            "revert_to": journal.revert_target(entries, row.id, row.package.name, row.pinned),
        })
    used = {name for name, _ in packages}
    lines = list(packages.values()) + [{"name": p.name, "latest": None, "error": None, "repos": 0}
                                       for p in PACKAGES if p.name not in used]
    return {"packages": sorted(lines, key=lambda p: p["name"]), "repos": repos, "prs_read_at": github.get("fetched_at")}

"""A pinning repo's base branch against ``origin``'s: the pin it has there, and catching up to it.

A merge pushes the base to ``origin``, so a move cut off a base that is behind it is refused
there. Before a move the base is fetched and, when it is only behind, fast-forwarded; the listing
reads the same base from the local tracking ref, with no network.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Optional, Tuple

from src import git_upstream
from src.git_utils import run_git, run_git_proc
from src.package_sync.pins import pinned, version
from src.package_sync.repos import PinnedRepo, find, pinned_repos
from src.scanner import ProjectDir, git_status

logger = logging.getLogger(__name__)


def base_of(row: PinnedRepo) -> str:
    """The branch a move starts from and merges into."""
    return row.settings.base or git_status(row.path).default_branch or "main"


def _tracking(base: str) -> str:
    return f"refs/remotes/origin/{base}"


def _pin_at_origin(row: PinnedRepo, base: str) -> Optional[str]:
    """The pin on ``origin``'s base as last fetched; None when it has none that can be read."""
    text = run_git(row.path, ["show", f"{_tracking(base)}:{row.settings.requirements}"])
    return None if text is None else pinned(row.package, text)


def listed_pin(row: PinnedRepo) -> Tuple[str, str]:
    """``(pin, local_pin)``: the pin to show, and the checkout's own where it is stale, else empty.

    ``origin``'s pin counts only while the local base is behind it; a base that is level or
    ahead, or has nothing to compare with, shows its own.
    """
    if not git_upstream.has_origin(row.path):
        return row.pinned, ""
    base = base_of(row)
    counts = git_upstream.ahead_behind(row.path, base)
    theirs = _pin_at_origin(row, base) if counts and counts[1] else None
    if theirs is None or theirs == row.pinned:
        return row.pinned, ""
    return theirs, row.pinned


@dataclass(frozen=True)
class Caught:
    """Where the base stands before a move: ``row`` to move, unless ``current`` or ``refused`` says why not."""

    row: PinnedRepo
    current: str = ""  # origin already has the target
    refused: str = ""  # the base could not be brought level with origin


def catch_up(row: PinnedRepo, base: str, target: str) -> Caught:
    """Fetch ``origin`` and bring a base that is only behind it level, re-reading the repo's pin."""
    if not git_upstream.has_origin(row.path):
        return Caught(row)
    fetched = git_upstream.fetch(row.path)
    if not fetched.ok:
        return Caught(row, refused=f"its origin could not be fetched, so whether the local {base} is behind it "
                                   f"is unknown ({fetched.error})")
    probe = run_git_proc(row.path, ["rev-parse", "--verify", "--quiet", _tracking(base)])
    if probe is not None and probe.returncode == 1:
        return Caught(row)  # origin has no such branch yet: nothing to be behind
    counts = git_upstream.ahead_behind(row.path, base)
    if counts is None:
        return Caught(row, refused=f"the local {base} could not be compared with origin's")
    ahead, behind = counts
    if not behind:
        return Caught(row)
    theirs = _pin_at_origin(row, base)
    # A move forward is also done when origin is past it; a revert only when origin is on it.
    forward = version(target) > version(row.pinned)
    if theirs is not None and (theirs == target or (forward and version(theirs) > version(target))):
        return Caught(row, current=f"already on {theirs} at origin; the local {base} is behind")
    if ahead:
        return Caught(row, refused=f"local {base} is behind origin and has commits of its own, "
                                   "so it could not be fast-forwarded")
    moved = git_upstream.guarded_fast_forward(row.path, _tracking(base))
    if not moved.ok:
        return Caught(row, refused=f"local {base} is behind origin and could not be fast-forwarded ({moved.detail})")
    logger.info("ℹ️ package sync: %s: fast-forwarded %s by %d commits (restored untracked: %s)",
                row.name, base, behind, ", ".join(moved.restored) or "none")
    if moved.kept_aside:
        return Caught(row, refused=f"local {base} was fast-forwarded, but files it untracks were not put back: "
                                   f"{', '.join(moved.kept_aside)} (copies in {moved.stash})")
    fresh = find(pinned_repos([ProjectDir(row.id, row.name, row.path)]), row.id, row.package.name)
    if fresh is None:
        return Caught(row, refused=f"origin's {base} no longer pins {row.package.name}")
    return Caught(fresh)

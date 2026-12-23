"""Close the update bot's pull requests that a repo has already moved past.

A pull request is superseded when the version it moves to is at or below the pin on the repo's
base branch **on GitHub**: a local pin that was never pushed closes nothing. Only the bot's own
branch (``<slug>-bump/v<X.Y.Z>`` in the same repo, aimed at that base) is touched. Each one gets a
"superseded by vX.Y.Z" comment, is closed, is read back, and then loses its branch by a plain
delete. Anything that could not be confirmed is ``unknown`` with its reason, never ``closed``.
"""

from __future__ import annotations

import logging
import re
from typing import Any, Dict, List

from src.clients import github_prs
from src.clients.github import GhError
from src.package_sync.pins import pinned, version
from src.package_sync.repos import PinnedRepo
from src.scanner import git_status, github_repo_url

logger = logging.getLogger(__name__)

CLOSED, UNKNOWN = "closed", "unknown"


def _unknown(note: str, number: Any = None) -> Dict[str, Any]:
    return {"number": number, "state": UNKNOWN, "note": note}


def _close(owner: str, repo: str, number: int, branch: str, pin: str) -> Dict[str, Any]:
    try:
        github_prs.close_pr(owner, repo, number, f"superseded by v{pin}")
        state = github_prs.pr_state(owner, repo, number)
    except GhError as exc:
        return _unknown(f"PR #{number} is superseded by v{pin}, but closing it is not confirmed ({exc})", number)
    if state != "closed":
        return _unknown(f"PR #{number} is superseded by v{pin}, but GitHub reads it as {state}", number)
    note = f"closed PR #{number}, superseded by v{pin}"
    try:
        github_prs.delete_branch(owner, repo, branch)
    except GhError as exc:
        note += f"; its branch {branch} was not deleted ({exc})"
    return {"number": number, "state": CLOSED, "note": note}


def close_superseded(row: PinnedRepo, owner: str) -> List[Dict[str, Any]]:
    """``[{number, state, note}]`` for each superseded bot PR of ``row``; empty when there is none.

    Only repos of ``owner`` are looked at, the ones the Board reads GitHub for.
    """
    url = github_repo_url(row.path)
    if not url or not owner:
        return []
    repo_owner, _, repo = url.removeprefix("https://github.com/").partition("/")
    if repo_owner.lower() != owner.lower():
        return []
    base = row.settings.base or git_status(row.path).default_branch or "main"
    bot_branch = re.compile(re.escape(row.package.bot_branch_prefix) + r"(\d+\.\d+\.\d+)")
    try:
        found = []
        for pr in github_prs.open_prs(repo_owner, repo):
            match = bot_branch.fullmatch(str(pr.get("headRefName") or ""))
            if match and pr.get("isCrossRepository") is False and pr.get("baseRefName") == base:
                found.append((int(pr["number"]), match[0], match[1]))
        if not found:
            return []
        pin = pinned(row.package, github_prs.file_text(repo_owner, repo, row.settings.requirements, base))
    except (GhError, KeyError, TypeError, ValueError) as exc:
        return [_unknown(f"whether the update bot has a superseded PR is unknown ({exc})")]
    if pin is None:
        return [_unknown(f"whether the update bot's PR is superseded is unknown (no pin line on GitHub's {base})")]
    out = [_close(repo_owner, repo, number, branch, pin)
           for number, branch, to in found if version(to) <= version(pin)]
    for pr in out:
        logger.info("ℹ️ package sync: %s %s: %s", row.name, row.package.name, pr["note"])
    return out

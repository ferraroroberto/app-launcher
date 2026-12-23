"""One repo's pull requests, read and closed live through ``gh``.

:mod:`src.clients.github` holds the cached fleet-wide reads; these calls ask GitHub now, because
package sync closes a pull request on what they answer. Each raises
:class:`~src.clients.github.GhError` when GitHub did not answer or refused.
"""

from __future__ import annotations

import json
import urllib.parse
from typing import Any, Dict, List

from src.clients import github


def open_prs(owner: str, repo: str) -> List[Dict[str, Any]]:
    """Every open PR of one repo, read live: number, head and base branch, and whether a fork sent it."""
    out = github._run_gh(["pr", "list", "--repo", f"{owner}/{repo}", "--state", "open", "--limit", "100",
                          "--json", "number,headRefName,baseRefName,isCrossRepository"])
    try:
        data = json.loads(out)
    except ValueError as exc:
        raise github.GhError(f"gh returned unparseable JSON: {exc}") from exc
    if not isinstance(data, list) or not all(isinstance(pr, dict) for pr in data):
        raise github.GhError("gh pr list printed no list")
    return data


def file_text(owner: str, repo: str, path: str, ref: str) -> str:
    """One file's text on ``ref`` as GitHub holds it now."""
    where = f"repos/{owner}/{repo}/contents/{urllib.parse.quote(path)}?ref={urllib.parse.quote(ref, safe='')}"
    return github._run_gh(["api", "-H", "Accept: application/vnd.github.raw+json", where])


def close_pr(owner: str, repo: str, number: int, comment: str) -> None:
    """Close a PR with a comment; :func:`pr_state` is what confirms it."""
    github._run_gh(["pr", "close", str(number), "--repo", f"{owner}/{repo}", "--comment", comment])


def pr_state(owner: str, repo: str, number: int) -> str:
    """``open``, ``closed`` or ``merged``; :class:`~src.clients.github.GhError` when unread."""
    out = github._run_gh(["pr", "view", str(number), "--repo", f"{owner}/{repo}", "--json", "state"])
    try:
        return str(json.loads(out)["state"]).lower()
    except (ValueError, KeyError, TypeError) as exc:
        raise github.GhError(f"gh pr view printed no state: {exc}") from exc


def delete_branch(owner: str, repo: str, branch: str) -> None:
    """Delete one branch on GitHub by its exact name."""
    github._run_gh(["api", "-X", "DELETE", f"repos/{owner}/{repo}/git/refs/heads/{urllib.parse.quote(branch)}"])

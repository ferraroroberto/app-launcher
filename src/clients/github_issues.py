"""Issue lookups over ``gh``, beside :mod:`src.clients.github`, which files them."""

from __future__ import annotations

import json
from typing import Optional

from src.clients import github


def open_issue_titled(owner: str, repo: str, title: str) -> Optional[str]:
    """The URL of an open issue on ``owner/repo`` with exactly ``title``, else None.

    :class:`~src.clients.github.GhError` when the list did not read, so a caller never files blind.
    """
    out = github._run_gh(["issue", "list", "--repo", f"{owner}/{repo}", "--state", "open",
                          "--limit", "500", "--json", "title,url"])
    try:
        return next((str(r["url"]) for r in json.loads(out) if r["title"] == title), None)
    except (ValueError, KeyError, TypeError) as exc:
        raise github.GhError(f"gh issue list printed no issues: {exc}") from exc

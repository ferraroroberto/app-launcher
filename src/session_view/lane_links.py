"""What a session's lane points at: its issue's page and the brief it was started with.

The sessions poll joins ``issue`` (``repo#N``) to each session from the
active-issue markers; :func:`attach` adds ``issue_url`` and ``has_brief`` beside
it, which decide whether the session menus show Issue and Brief. Briefs are kept
per issue (:mod:`src.chief.lanes.playbooks`), so a lane started again shows the
brief it was last started with.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from src.chief.lanes import playbooks
from src.scanner import issue_url


def split_issue(issue: object) -> Optional[Tuple[str, int]]:
    """The repo and number of ``<repo>#<number>``, else ``None``."""
    repo, _, number = str(issue or "").rpartition("#")
    # The repo becomes a folder name under the projects folder, never a path.
    if not repo or Path(repo).name != repo or not number.isdecimal():
        return None
    return repo, int(number)


def _issue_page(projects_dir: Path, session: Dict[str, Any], repo: str, number: int) -> Optional[str]:
    url = issue_url(projects_dir / repo, number)
    folder = Path(str(session.get("project_dir") or ""))
    # A repo kept outside the projects folder: the session's own checkout or worktree of it.
    if url is None and (folder.name.lower() + "-wt-").startswith(repo.lower() + "-wt-"):
        url = issue_url(folder, number)
    return url


def attach(sessions: List[Dict[str, Any]], projects_dir: Path) -> None:
    """Set ``issue_url`` and ``has_brief`` on every session from its ``issue``."""
    briefs = set(playbooks.lane_brief_keys())
    for session in sessions:
        lane = split_issue(session.get("issue"))
        session["issue_url"] = _issue_page(projects_dir, session, *lane) if lane else None
        session["has_brief"] = bool(lane) and playbooks.lane_key(*lane) in briefs


def brief_for(issue: object) -> Optional[str]:
    """The brief text on file for ``repo#N``, or ``None``."""
    lane = split_issue(issue)
    return playbooks.lane_brief(*lane) if lane else None

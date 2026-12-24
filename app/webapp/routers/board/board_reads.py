"""Plain-data reads the voice connector asks for, so it needs no chief turn.

    GET /api/board/issues/{repo}/{number}       → one issue's text, comments and
                                                  stage issues (token-gated)
    GET /api/board/proof/{repo}/{number}/detail → a PR's or issue's stored
                                                  verdict, owner notes, proof
                                                  text and screenshots
                                                  (Tailscale + passkey)
    GET /api/board/design-review                → the open design-review findings
                                                  per repo (token-gated)

All three only read: nothing is judged, marked or written. The issue and
design-review reads run ``gh`` once per call and are never polled. Mounted on
``board.router`` like :mod:`app.webapp.routers.board.board_owner`.
"""

from __future__ import annotations

import logging
import re
from typing import Any, Dict

from fastapi import APIRouter, HTTPException, Request

from app.webapp.route_pools import BOARD_FILES, OUTBOUND, run_on
from src.board import design_findings
from src.board.proof import proof_detail
from src.clients import github as github_client
from src.clients import github_issues
from src.webapp_config import WebappConfig

logger = logging.getLogger(__name__)
router = APIRouter()

_REPO = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,99}$")


def _check(repo: str, number: int) -> None:
    if not _REPO.match(repo) or number <= 0:
        raise HTTPException(status_code=400, detail="expected a repo name and a positive number")


@router.get("/api/board/issues/{repo}/{number}")
async def get_board_issue(request: Request, repo: str, number: int) -> Dict[str, Any]:
    _check(repo, number)
    cfg: WebappConfig = request.app.state.webapp_config
    try:
        issue = await run_on(OUTBOUND, github_issues.issue_detail, cfg.github_owner, repo, number)
    except github_client.GhError as exc:
        logger.warning("⚠️ issue %s#%s not read: %s", repo, number, exc)
        raise HTTPException(status_code=502, detail="GitHub could not be read")
    if issue is None:
        raise HTTPException(status_code=404, detail="no issue with that number")
    return issue


@router.get("/api/board/proof/{repo}/{number}/detail")
async def get_board_proof_detail(request: Request, repo: str, number: int) -> Dict[str, Any]:
    """Screenshots of the real app, so the same gate as the report itself. The
    owner's answers among the issue's comments are ``unknown`` when unread."""
    _check(repo, number)
    cfg: WebappConfig = request.app.state.webapp_config
    detail = await run_on(BOARD_FILES, proof_detail.build, repo, number, cfg.projects_dir)
    issue = detail["issue"] or number
    try:
        read = await run_on(OUTBOUND, github_issues.issue_detail, cfg.github_owner, repo, issue)
    except github_client.GhError as exc:
        logger.warning("⚠️ proof notes %s#%s not read: %s", repo, issue, exc)
        detail["comment_notes"] = proof_detail.UNKNOWN
    else:
        detail["comment_notes"] = proof_detail.comment_notes((read or {}).get("comments") or [])
    return detail


@router.get("/api/board/design-review")
async def get_design_review(request: Request) -> Dict[str, Any]:
    """``available: false`` means the findings are unknown, never that none are open."""
    cfg: WebappConfig = request.app.state.webapp_config
    try:
        issues, truncated = await run_on(
            OUTBOUND, github_issues.open_issues_labelled, cfg.github_owner, design_findings.LABEL)
    except github_client.GhError as exc:
        logger.warning("⚠️ design-review issues not read: %s", exc)
        return {"available": False, "truncated": False, "repos": []}
    repos = sorted((design_findings.repo_entry(i) for i in issues), key=lambda r: str(r["repo"]))
    return {"available": True, "truncated": truncated, "repos": repos}

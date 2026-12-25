"""A session's checkout as git sees it: the repo diff the session ⋮ menu opens.

    GET /api/claude-code/sessions/{sid}/repo-changes       → the checkout's working-tree file list
    GET /api/claude-code/sessions/{sid}/repo-changes/diff  → one file's diff

The same read-only panel as the project ⋮ → *Show diff*, for the folder the
session runs in (its worktree when it has one), so it also lists work from
outside the session — the panel says so. The folder comes from the
session-host's row, never from the browser; there is no discard here.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Dict

from fastapi import APIRouter, HTTPException, Query, Request

from app.webapp.hot_poll import run_on_session_files
from app.webapp.route_pools import OUTBOUND, run_on
from app.webapp.routers.board.board_spawn import (
    SESSION_HOST_UNREACHABLE,
    read_live_sessions,
)
from src.git_utils import run_git
from src.safe_files.safe_redact import redact
from src.session_view.files.git_changes import file_diff, is_git_repo, list_changes

logger = logging.getLogger(__name__)

router = APIRouter()


async def _checkout(request: Request, sid: str) -> Path:
    """The session's folder when git can read it, else the HTTP error to answer with."""
    port = request.app.state.webapp_config.session_host_port
    live, host_error = await run_on_session_files("read_live_sessions", read_live_sessions, port)
    session = next((s for s in live if str(s.get("session_id")) == str(sid)), None)
    if session is None:
        raise HTTPException(status_code=503 if host_error else 404,
                            detail=SESSION_HOST_UNREACHABLE if host_error else "This session has ended")
    folder = str(session.get("project_dir") or "")
    path = Path(folder) if folder else None
    if path is None or not is_git_repo(path):
        raise HTTPException(status_code=409, detail="not a git repository")
    # list_changes reads a failed status as no changes, so ask first.
    if run_git(path, ["rev-parse", "--git-dir"]) is None:
        raise HTTPException(status_code=503, detail="This checkout can't be read.")
    return path


@router.get("/api/claude-code/sessions/{sid}/repo-changes")
async def session_repo_changes(sid: str, request: Request) -> Dict[str, Any]:
    path = await _checkout(request, sid)
    body = (await run_on(OUTBOUND, list_changes, path)).to_dict()
    logger.info("ℹ️ session repo diff %s: %d files", sid[:8], len(body.get("files", [])))
    return {"id": sid, "name": path.name, "dir": str(path), **body}


@router.get("/api/claude-code/sessions/{sid}/repo-changes/diff")
async def session_repo_file_diff(sid: str, request: Request, path: str = Query(default="")) -> Dict[str, Any]:
    folder = await _checkout(request, sid)
    try:
        result = await run_on(OUTBOUND, file_diff, folder, path)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=f"bad path: {exc}") from exc
    except OSError as exc:
        raise HTTPException(status_code=500, detail=redact(exc)) from exc
    return result.to_dict()

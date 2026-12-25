"""The Board's "Leftover worktrees" card: one leftover's changes, Keep, Remove.

    GET  /api/board/worktrees[?refresh=1]         → the last sweep pass's list
                                                    (token-gated)
    GET  /api/board/worktrees/{wid}/changes       → its working-tree file list (token-gated)
    GET  /api/board/worktrees/{wid}/changes/diff  → one file's diff (token-gated)
    POST /api/board/worktrees/{wid}/keep      → hide it until it changes
                                                (Tailscale + passkey)
    POST /api/board/worktrees/{wid}/remove    → start removing it through fleet-config's safe
                                                helper as a background job, answered with the
                                                list, whose `removals` say how it goes; a second
                                                tap while it runs starts none (Tailscale + passkey)

``wid`` is the list's own id, so a folder never comes from the browser. When
the sweep runs is :mod:`app.webapp.worktree_sweep`'s.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict

from fastapi import APIRouter, HTTPException, Request

from app.webapp import worktree_sweep
from app.webapp.route_pools import BOARD_FILES, OUTBOUND, SWEEP, run_on
from app.webapp.routers._helpers import maybe_json
from src.git_utils import run_git
from src.safe_files.safe_redact import redact
from src.session_view.files.git_changes import file_diff, list_changes
from src.worktrees.service import NotListed, Refused

router = APIRouter()

_GONE = "That worktree is no longer on the list."


def _readable_tree(wid: str) -> Path:
    try:
        path = worktree_sweep.RUNNER.sweep.path_of(wid)
    except NotListed:
        raise HTTPException(status_code=404, detail=_GONE)
    # list_changes reads a failed status as no changes, so ask first.
    if not (path / ".git").exists() or run_git(path, ["rev-parse", "--git-dir"]) is None:
        raise HTTPException(status_code=503, detail="This worktree can't be read.")
    return path


def _changes(wid: str) -> Dict[str, Any]:
    path = _readable_tree(wid)
    return {"id": wid, "name": path.name, "dir": str(path), **list_changes(path).to_dict()}


def _diff(wid: str, rel: str) -> Dict[str, Any]:
    try:
        return file_diff(_readable_tree(wid), rel).to_dict()
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=f"bad path: {exc}")


@router.get("/api/board/worktrees")
async def worktree_list(request: Request, refresh: bool = False) -> Dict[str, Any]:
    """Copied from memory; a pass it starts runs behind, on the sweep pool.

    Only ``state: "ok"`` makes an empty ``items`` mean nothing is left over;
    ``off`` is an instance that never sweeps. A viewed Board re-reads a stale
    list; ``refresh`` (the Board's ↻) re-reads at once.
    """
    runner = worktree_sweep.RUNNER
    cfg = request.app.state.webapp_config
    if refresh:
        runner.request(cfg, apply=False)
    else:
        runner.on_view(cfg)
    return await run_on(BOARD_FILES, runner.section)


@router.get("/api/board/worktrees/{wid}/changes")
async def worktree_changes(wid: str) -> Dict[str, Any]:
    return await run_on(OUTBOUND, _changes, wid)


@router.get("/api/board/worktrees/{wid}/changes/diff")
async def worktree_diff(wid: str, path: str = "") -> Dict[str, Any]:
    return await run_on(OUTBOUND, _diff, wid, path)


async def _decide(request: Request, wid: str, action: str) -> Dict[str, Any]:
    """Run Keep or Remove and answer with the list as it now stands."""
    body = await maybe_json(request)
    mark = body.get("mark")
    if mark is not None and not isinstance(mark, str):
        raise HTTPException(status_code=400, detail="mark must be a string or null")
    runner = worktree_sweep.RUNNER
    cfg = request.app.state.webapp_config
    try:
        if action == "keep":
            await run_on(OUTBOUND, runner.sweep.keep, wid, mark)
        else:
            # Starting is cheap; the removal itself runs on the sweep pool and the card
            # follows it in the list's `removals`. A second tap while one runs starts none.
            await run_on(
                OUTBOUND, runner.sweep.start_removal, wid, mark, worktree_sweep.settings_from(cfg),
                lambda: worktree_sweep.live_cards(cfg.session_host_port), SWEEP.submit,
            )
    except NotListed:
        raise HTTPException(status_code=404, detail=_GONE)
    except Refused as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    except OSError as exc:
        raise HTTPException(status_code=500, detail=f"not saved: {redact(exc)}")
    return await run_on(BOARD_FILES, runner.section)


@router.post("/api/board/worktrees/{wid}/keep")
async def keep_worktree(wid: str, request: Request) -> Dict[str, Any]:
    return await _decide(request, wid, "keep")


@router.post("/api/board/worktrees/{wid}/remove")
async def remove_worktree(wid: str, request: Request) -> Dict[str, Any]:
    return await _decide(request, wid, "remove")

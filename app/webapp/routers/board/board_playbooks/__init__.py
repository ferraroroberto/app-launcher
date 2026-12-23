"""Board playbooks: a successful lane's dispatch brief, kept under a name.

    GET    /api/board/playbooks            → the playbooks (no text) and the lanes
                                             whose brief is on file (token-only)
    POST   /api/board/playbooks/save       → keep a lane's brief under a name
                                             (Tailscale + passkey)
    GET    /api/board/playbooks/{id}       → one playbook with its text
    PATCH  /api/board/playbooks/{id}       → rename it and/or replace its text
    DELETE /api/board/playbooks/{id}       → delete it

A playbook pre-fills a dispatch through ``POST /api/board/issues/start``'s
``playbook`` field (see :func:`app.webapp.routers.board.board.start_issue`), so the
list route carries no brief text and stays readable by the Board's poll; every
route that returns or changes text is passkey-gated. The store and its rules:
:mod:`src.chief.lanes.playbooks`. Mounted on ``board.router`` like
:mod:`app.webapp.routers.board.board_owner`.
"""

from __future__ import annotations

from typing import Any, Dict, Optional, Tuple

from fastapi import APIRouter, HTTPException, Request

from app.webapp.route_pools import BOARD_FILES, run_on
from app.webapp.routers._helpers import maybe_json
from src.chief.lanes import dispatch_brief, playbooks

router = APIRouter()


async def _store(fn, *args, **kwargs):
    """Run a playbook store call off the loop, its refusals as the HTTP error."""
    try:
        return await run_on(BOARD_FILES, lambda: fn(*args, **kwargs))
    except playbooks.PlaybookError as exc:
        raise HTTPException(status_code=exc.status, detail=exc.detail)
    except OSError:
        raise HTTPException(status_code=500, detail="playbooks not written")


@router.get("/api/board/playbooks")
async def get_playbooks() -> Dict[str, Any]:
    items = await run_on(BOARD_FILES, playbooks.list_playbooks)
    lanes = await run_on(BOARD_FILES, playbooks.lane_brief_keys)
    return {"playbooks": items, "lane_briefs": lanes}


@router.post("/api/board/playbooks/save")
async def save_playbook(request: Request) -> Dict[str, Any]:
    """Body: ``{"repo": str, "number": int, "name": str}``. 404 when that lane's brief is gone."""
    body = await maybe_json(request)
    repo, number = body.get("repo"), body.get("number")
    if (
        not isinstance(repo, str) or not repo.strip()
        or not isinstance(number, int) or isinstance(number, bool) or number < 1
    ):
        raise HTTPException(status_code=400, detail="repo must be a string and number a positive integer")
    return await _store(playbooks.save_from_lane, repo, number, body.get("name"))


@router.get("/api/board/playbooks/{playbook_id}")
async def get_playbook(playbook_id: str) -> Dict[str, Any]:
    found = await run_on(BOARD_FILES, playbooks.get_playbook, playbook_id)
    if found is None:
        raise HTTPException(status_code=404, detail="no such playbook")
    return found


@router.patch("/api/board/playbooks/{playbook_id}")
async def patch_playbook(playbook_id: str, request: Request) -> Dict[str, Any]:
    """Body: ``{"name"?: str, "text"?: str}``; at least one."""
    body = await maybe_json(request)
    if body.get("name") is None and body.get("text") is None:
        raise HTTPException(status_code=400, detail="send a name or a text to change")
    return await _store(
        playbooks.update_playbook, playbook_id, name=body.get("name"), text=body.get("text"))


@router.delete("/api/board/playbooks/{playbook_id}")
async def delete_playbook(playbook_id: str) -> Dict[str, Any]:
    if not await _store(playbooks.delete_playbook, playbook_id):
        raise HTTPException(status_code=404, detail="no such playbook")
    return {"deleted": True, "id": playbook_id}


def _validated_brief(body: Dict[str, Any]) -> Optional[str]:
    """The body's dispatch brief, ``None`` when absent; 400 when invalid."""
    if body.get("brief") is None:
        return None
    try:
        return dispatch_brief.validate_brief(body.get("brief"))
    except dispatch_brief.BriefError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


async def resolve_brief(body: Dict[str, Any]) -> Tuple[Optional[str], str]:
    """``(brief, playbook id)`` for a start; the id is ``""`` without a playbook.

    A ``playbook`` id pre-fills the brief from that playbook's text; a ``brief``
    sent beside it is the owner's edit of that text and wins. An unknown id is
    a 404 rather than a silent brief-less start.
    """
    brief = _validated_brief(body)
    pid = body.get("playbook")
    if pid is None:
        return brief, ""
    found = await run_on(BOARD_FILES, playbooks.get_playbook, str(pid))
    if found is None:
        raise HTTPException(status_code=404, detail="no such playbook")
    return (found["text"] if brief is None else brief), found["id"]


def remember_brief(repo: str, number: int, brief: str, playbook_id: str) -> None:
    """Keep what a launched lane was briefed with, and stamp the playbook it came from."""
    playbooks.record_lane_brief(repo, number, brief)
    if playbook_id:
        playbooks.mark_used(playbook_id)

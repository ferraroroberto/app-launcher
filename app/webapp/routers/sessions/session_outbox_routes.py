"""Coding tab: files an agent sends to the owner's chat view.

``POST /api/claude-code/sessions/{sid}/outbox`` — ``{"path", "caption"?}``.
**Loopback-only**: the caller is an agent running on this PC (a companion
``send_file`` script, any harness). A request from anywhere else is refused
outright, passkey or not — sending a file is the agent's act, never the
phone's. The file is checked and copied by :mod:`src.session_view.files.outbox`; each
refusal comes back with its own ``reason`` and status.

``GET /api/claude-code/sessions/{sid}/outbox`` lists a session's entries and
``GET .../outbox/{entry_id}`` serves one entry's bytes. Both are
terminal-grade content behind the Tailscale + passkey gate
(``middleware._TERMINAL_GUARD_RULES``), like ``/transcript/image``.

The Chat pane does not poll the list: the transcript page and live tick
carry the outbox alongside the entries (``session_transcript.py``), so a
chat being read costs no extra request.

A file a chat reply names goes through the same guards, read live from
disk for the Chat pane's file chips (:mod:`src.session_view.files.file_peek`):
``POST .../files/probe`` (``{"paths": [...]}``) answers per path whether a
chip may open it, from a stat alone, and ``GET .../files/raw?path=...``
(``&download=1`` for an attachment) serves one file's bytes. Both are
Tailscale + passkey, and read-only.

A chip naming a folder opens the folder view
(:mod:`src.session_view.files.folder_view`): ``GET .../files/folder?path=...``
lists it and ``GET .../files/folder/raw?path=...`` serves one viewable file
in it, both read-only. ``POST .../files/folder/open`` (``{"path"}``) opens the
folder in Explorer on the PC and, like the outbox post, takes the PC itself
only: a remote viewer never starts a process here.

Bodies, paths and captions are never logged; a refusal logs its reason.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Dict, Optional
from urllib.parse import quote

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import FileResponse, Response

from app.webapp.route_pools import OUTBOUND, SESSION_FILES, SESSION_HOST, run_on
from app.webapp.routers._helpers import MAX_JSON_BYTES
from app.webapp.routers.board.board_spawn import (
    SESSION_HOST_UNREACHABLE,
    read_live_sessions,
)
from src import instance_role
from src.middleware import is_pc_itself
from src.safe_files.safe_body import limited_json
from src.session_view.files import file_peek, folder_view
from src.session_view.files import outbox as session_outbox
from src.session_view.files.git_changes import open_folder
from src.webapp_config import WebappConfig

logger = logging.getLogger(__name__)

router = APIRouter()

# A refusal's HTTP status: each condition its own, so a caller that only
# reads the status still tells them apart where it matters.
_REFUSAL_STATUS = {
    "bad_request": 400,
    "not_found": 404,
    "not_a_file": 422,
    "not_a_folder": 422,
    "out_of_root": 403,
    "secret_file": 403,
    "too_large": 413,
    "type_not_allowed": 415,
    "content_mismatch": 415,
}


def refusal_error(exc: session_outbox.OutboxRefusal) -> HTTPException:
    return HTTPException(
        status_code=_REFUSAL_STATUS.get(exc.reason, 400),
        detail={"reason": exc.reason, "message": exc.message},
    )


def file_headers(name: str, media: str) -> Dict[str, str]:
    """Headers for serving a sent file. Nothing stores it (a private
    capture), nothing sniffs it into another type, the name is a quoted
    ``filename*`` (never raw header text), and anything but a PDF — which
    the browser's own viewer must be free to render — is sandboxed; HTML
    under :data:`~src.session_view.files.outbox.HTML_CSP`, so a direct open in a tab
    runs no script either. An archive is opaque bytes, so it is an
    ``attachment``, never shown inline."""
    disposition = "attachment" if media == session_outbox.ARCHIVE_MEDIA else "inline"
    headers = {
        "Cache-Control": "no-store",
        "X-Content-Type-Options": "nosniff",
        "Content-Disposition": disposition + "; filename*=UTF-8''" + quote(name, safe=""),
    }
    if media == session_outbox.HTML_MEDIA:
        headers["Content-Security-Policy"] = session_outbox.HTML_CSP
    elif media != session_outbox.PDF_MEDIA:
        headers["Content-Security-Policy"] = "sandbox; default-src 'none'"
    return headers


def outbox_fields(sid: str, seen_rev: Optional[int]) -> Dict[str, Any]:
    """What a transcript page or live tick carries about the outbox:
    ``outbox_rev`` always, and the full ``outbox`` list only when it differs
    from ``seen_rev`` (the rev the client already holds)."""
    found = session_outbox.listing(sid)
    out: Dict[str, Any] = {"outbox_rev": found["rev"]}
    if seen_rev is None or seen_rev != found["rev"]:
        out["outbox"] = found["entries"]
    return out


def reach_settings(cfg: WebappConfig) -> Dict[str, Any]:
    """The "open files anywhere" setting, as every reader of the roots takes it."""
    return {"anywhere": cfg.outbox_allow_any_local_path}


async def _live_project_dir(sid: str, cfg: WebappConfig) -> Optional[str]:
    """The live session's folder, else the HTTP error saying why there is none."""
    live, host_error = await run_on(SESSION_HOST, read_live_sessions, cfg.session_host_port)
    session = next((s for s in live if str(s.get("session_id")) == str(sid)), None)
    if session is None:
        if host_error:
            raise HTTPException(
                status_code=503,
                detail={"reason": SESSION_HOST_UNREACHABLE, "message": "the session-host is not answering"},
            )
        raise HTTPException(
            status_code=404,
            detail={"reason": "session_not_found", "message": "no live session with that id"},
        )
    return str(session.get("project_dir") or "") or None


@router.post("/api/claude-code/sessions/{sid}/outbox")
async def post_outbox(sid: str, request: Request) -> Dict[str, Any]:
    """Send a file to this session's chat (loopback only)."""
    client_host = request.client.host if request.client else ""
    if not is_pc_itself(client_host, request.headers):
        logger.info("ℹ️ outbox %s refused: not loopback", sid[:8])
        raise HTTPException(
            status_code=403,
            detail={"reason": "loopback_only", "message": "the outbox takes files from this PC only"},
        )
    try:
        body = await limited_json(request, MAX_JSON_BYTES)
    except ValueError:
        body = None
    if not isinstance(body, dict) or not isinstance(body.get("path"), str):
        raise HTTPException(
            status_code=400,
            detail={"reason": "bad_request", "message": 'expected JSON {"path": "...", "caption": "..."}'},
        )
    cfg: WebappConfig = request.app.state.webapp_config
    project_dir = await _live_project_dir(sid, cfg)
    roots = session_outbox.allowed_roots(project_dir, cfg.outbox_scratch_roots, **reach_settings(cfg))
    try:
        entry = await run_on(SESSION_FILES,
            session_outbox.post, sid, body["path"], body.get("caption"), project_dir, roots,
        )
    except session_outbox.OutboxRefusal as exc:
        logger.info("ℹ️ outbox %s refused: %s", sid[:8], exc.reason)
        raise refusal_error(exc) from None
    return {"ok": True, "session_id": sid, "entry": entry}


@router.get("/api/claude-code/sessions/{sid}/outbox")
async def list_outbox(sid: str) -> Dict[str, Any]:
    """A session's sent files, oldest first (Tailscale + passkey)."""
    found = await run_on(SESSION_FILES, session_outbox.listing, sid)
    return {"session_id": sid, **found}


@router.get("/api/claude-code/sessions/{sid}/outbox/{entry_id}")
async def outbox_file(sid: str, entry_id: str) -> Response:
    """One sent file's bytes (Tailscale + passkey)."""
    found = await run_on(SESSION_FILES, session_outbox.entry_file, sid, entry_id)
    if found is None:
        raise HTTPException(status_code=404, detail={"reason": "entry_not_found", "message": "no such file"})
    stored, entry = found
    media = str(entry.get("media") or "")
    if media not in session_outbox.SERVED_MEDIA:
        raise HTTPException(status_code=404, detail={"reason": "entry_not_found", "message": "no such file"})
    return FileResponse(
        Path(stored), media_type=media,
        headers=file_headers(str(entry.get("name") or "file"), media),
    )


@router.post("/api/claude-code/sessions/{sid}/files/probe")
async def probe_files(sid: str, request: Request) -> Dict[str, Any]:
    """Which files a reply names a chip may open (Tailscale + passkey)."""
    try:
        body = await limited_json(request, MAX_JSON_BYTES)
    except ValueError:
        body = None
    paths = body.get("paths") if isinstance(body, dict) else None
    if (
        not isinstance(paths, list)
        or len(paths) > file_peek.MAX_PROBE_PATHS
        or not all(isinstance(p, str) for p in paths)
    ):
        raise HTTPException(
            status_code=400,
            detail={
                "reason": "bad_request",
                "message": f'expected JSON {{"paths": [...]}} with at most {file_peek.MAX_PROBE_PATHS} paths',
            },
        )
    cfg: WebappConfig = request.app.state.webapp_config
    project_dir = await _live_project_dir(sid, cfg)
    found = await run_on(
        SESSION_FILES, file_peek.probe_many, paths, project_dir, cfg.outbox_scratch_roots, **reach_settings(cfg),
    )
    return {"session_id": sid, "files": found}


@router.get("/api/claude-code/sessions/{sid}/files/raw")
async def raw_file(
    sid: str, request: Request,
    path: str = Query(min_length=1, max_length=file_peek.MAX_PATH_CHARS),
    download: bool = Query(default=False),
) -> Response:
    """One named file's bytes (Tailscale + passkey), typed by its bytes and
    served under :func:`file_headers`; ``download`` makes it an attachment."""
    cfg: WebappConfig = request.app.state.webapp_config
    project_dir = await _live_project_dir(sid, cfg)
    roots = file_peek.roots_for(project_dir, cfg.outbox_scratch_roots, **reach_settings(cfg))
    try:
        resolved, data, kind, media = await run_on(SESSION_FILES, file_peek.read, path, project_dir, roots)
    except session_outbox.OutboxRefusal as exc:
        logger.info("ℹ️ file peek %s refused: %s", sid[:8], exc.reason)
        raise refusal_error(exc) from None
    headers = file_headers(resolved.name, media)
    if download:
        headers["Content-Disposition"] = headers["Content-Disposition"].replace("inline;", "attachment;", 1)
    logger.info("ℹ️ file peek %s served: %s, %d bytes, download=%s", sid[:8], kind, len(data), download)
    return Response(content=data, media_type=media, headers=headers)


def _from_the_pc(request: Request) -> bool:
    return is_pc_itself(request.client.host if request.client else "", request.headers)


@router.get("/api/claude-code/sessions/{sid}/files/folder")
async def list_named_folder(
    sid: str, request: Request,
    path: str = Query(min_length=1, max_length=file_peek.MAX_PATH_CHARS),
) -> Dict[str, Any]:
    """One folder's entries (Tailscale + passkey). ``on_pc`` says whether this
    caller may also open it in Explorer, so the page offers that only then."""
    cfg: WebappConfig = request.app.state.webapp_config
    project_dir = await _live_project_dir(sid, cfg)
    roots = file_peek.roots_for(project_dir, cfg.outbox_scratch_roots, **reach_settings(cfg))
    try:
        listed = await run_on(SESSION_FILES, folder_view.list_folder, path, project_dir, roots)
    except session_outbox.OutboxRefusal as exc:
        logger.info("ℹ️ folder view %s refused: %s", sid[:8], exc.reason)
        raise refusal_error(exc) from None
    return {"session_id": sid, "on_pc": _from_the_pc(request), **listed}


@router.get("/api/claude-code/sessions/{sid}/files/folder/raw")
async def folder_file(
    sid: str, request: Request,
    path: str = Query(min_length=1, max_length=file_peek.MAX_PATH_CHARS),
) -> Response:
    """One viewable file's bytes for the folder view (Tailscale + passkey),
    under its narrower rules: viewable types, tighter caps, hidden names."""
    cfg: WebappConfig = request.app.state.webapp_config
    project_dir = await _live_project_dir(sid, cfg)
    roots = file_peek.roots_for(project_dir, cfg.outbox_scratch_roots, **reach_settings(cfg))
    try:
        resolved, data, kind, media = await run_on(
            SESSION_FILES, folder_view.read_file, path, project_dir, roots,
        )
    except session_outbox.OutboxRefusal as exc:
        logger.info("ℹ️ folder view %s read refused: %s", sid[:8], exc.reason)
        raise refusal_error(exc) from None
    logger.info("ℹ️ folder view %s served: %s, %d bytes", sid[:8], kind, len(data))
    return Response(content=data, media_type=media, headers=file_headers(resolved.name, media))


@router.post("/api/claude-code/sessions/{sid}/files/folder/open")
async def open_named_folder(sid: str, request: Request) -> Dict[str, Any]:
    """Open one folder in Explorer on the PC (loopback only).

    The caller is checked before any path is looked at. A disposable e2e /
    verify instance launches nothing and answers ``opened: false``.
    """
    if not _from_the_pc(request):
        logger.info("ℹ️ folder open %s refused: not loopback", sid[:8])
        raise HTTPException(
            status_code=403,
            detail={"reason": "loopback_only", "message": "folders open on the PC only for the PC itself"},
        )
    try:
        body = await limited_json(request, MAX_JSON_BYTES)
    except ValueError:
        body = None
    path = body.get("path") if isinstance(body, dict) else None
    if not isinstance(path, str):
        raise HTTPException(
            status_code=400, detail={"reason": "bad_request", "message": 'expected JSON {"path": "..."}'},
        )
    cfg: WebappConfig = request.app.state.webapp_config
    project_dir = await _live_project_dir(sid, cfg)
    roots = file_peek.roots_for(project_dir, cfg.outbox_scratch_roots, **reach_settings(cfg))
    try:
        folder = await run_on(SESSION_FILES, file_peek.locate_folder, path, project_dir, roots)
    except session_outbox.OutboxRefusal as exc:
        logger.info("ℹ️ folder open %s refused: %s", sid[:8], exc.reason)
        raise refusal_error(exc) from None
    if instance_role.is_disposable():
        logger.info("ℹ️ folder open %s: disposable instance, not opening", sid[:8])
        return {"opened": False}
    try:
        await run_on(OUTBOUND, open_folder, folder)
    except OSError as exc:
        logger.warning("⚠️ folder open %s failed: %s", sid[:8], exc)
        raise HTTPException(
            status_code=503,
            detail={"reason": "open_failed", "message": "could not open the folder on the PC"},
        ) from exc
    return {"opened": True}

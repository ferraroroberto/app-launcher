"""Chat file chips: a file a reply names, probed and served read-only.

``POST /api/claude-code/sessions/{sid}/files/probe`` — ``{"paths": [...]}``
answers, per path, whether the chip may open it (a stat only, no read):
``{ok, name, kind, size, path}`` or ``{ok: false, reason, message}``.

``GET /api/claude-code/sessions/{sid}/files/raw?path=...`` serves one file's
bytes, ``&download=1`` as an attachment. The path goes through
:mod:`src.session_view.file_peek`: the session's folder, its worktrees, the
outbox's scratch roots and the machine's temp folder, with the outbox's
guards against ``..``, symlink and junction escapes.

Both are terminal-grade content behind the Tailscale + passkey gate
(``middleware._TERMINAL_GUARD_RULES``). Nothing here writes; paths and
bodies are never logged, only counts and refusal reasons.
"""

from __future__ import annotations

import logging
from typing import Any, Dict, Optional

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import Response

from app.webapp.route_pools import SESSION_FILES, SESSION_HOST, run_on
from app.webapp.routers.board_spawn import SESSION_HOST_UNREACHABLE, read_live_sessions
from app.webapp.routers.session_outbox_routes import file_headers, refusal_error
from src.session_view import file_peek
from src.session_view import outbox as session_outbox
from src.webapp_config import WebappConfig

logger = logging.getLogger(__name__)

router = APIRouter()


async def _project_dir(sid: str, cfg: WebappConfig) -> Optional[str]:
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


@router.post("/api/claude-code/sessions/{sid}/files/probe")
async def probe_files(sid: str, request: Request) -> Dict[str, Any]:
    """Which named files a chip may open (Tailscale + passkey)."""
    try:
        body = await request.json()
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
    project_dir = await _project_dir(sid, cfg)
    found = await run_on(SESSION_FILES, file_peek.probe_many, paths, project_dir, cfg.outbox_scratch_roots)
    return {"session_id": sid, "files": found}


@router.get("/api/claude-code/sessions/{sid}/files/raw")
async def raw_file(
    sid: str, request: Request,
    path: str = Query(min_length=1, max_length=file_peek.MAX_PATH_CHARS),
    download: bool = Query(default=False),
) -> Response:
    """One named file's bytes (Tailscale + passkey), typed by its bytes and
    served under the outbox's headers; ``download`` makes it an attachment."""
    cfg: WebappConfig = request.app.state.webapp_config
    project_dir = await _project_dir(sid, cfg)
    roots = file_peek.roots_for(project_dir, cfg.outbox_scratch_roots)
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

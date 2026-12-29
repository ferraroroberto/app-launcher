"""Life OS private-content file browser — read, delete and rename, path-jailed.

    GET    /api/skill-repo/file?path=…            → file content (Tailscale + passkey)
    GET    /api/skill-repo/file/transcript?path=… → a conversation log as Chat
                                                 transcript entries
    DELETE /api/skill-repo/file?path=…            → delete one conversation log
    POST   /api/skill-repo/file/rename            → rename one conversation log

Split off ``app/webapp/routers/life_os/life_os.py`` and mounted on ``life_os.router`` via
``include_router``, so ``app/webapp/server.py`` still registers one
``life_os.router``. ``life_os.py`` lists a skill's tree through
:func:`src.skill_repo.files.walk_files`. Every path, here and in the
conversations router, resolves through :class:`src.life_os.layout.LifeOsLayout`.

The content endpoints surface private, gitignored knowledge
(``context/`` ``memory/`` ``examples/`` ``conversations/`` + the shared
``identity/``). They are gated like the live terminal — refused over the
Cloudflare tunnel, Tailscale-only, passkey-required (see
``src/middleware/``) — and the file-content endpoint is
**path-jailed** to ``life_os_dir`` and the configured skill packs (the jail is
the whole security story for an endpoint that reads arbitrary files under a root).
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Dict

from fastapi import APIRouter, HTTPException, Request

from app.webapp.route_pools import LIFE_OS_FILES, SESSION_HOST, run_on
from app.webapp.routers._helpers import audit_off_loop, client_ip, maybe_json
from src import audit
from src.clients import session as session_client
from src.life_os import capture as life_os_capture
from src.life_os import delete as life_os_delete
from src.life_os import index as life_os_index
from src.life_os.history import history_source
from src.life_os.layout import LifeOsLayout
from src.skill_repo.files import TEXT_SUFFIXES, rel_to_root, renamed, sanitize_slug
from src.webapp_config import WebappConfig

logger = logging.getLogger(__name__)
router = APIRouter()

# Cap a single file read so a stray huge file can't blow up the phone.
_MAX_FILE_BYTES = 256 * 1024
# The transcript view parses the whole conversation rather than showing a
# screenful of it, so it reads further than the raw viewer; past this the
# tail is dropped and the response says so.
_MAX_TRANSCRIPT_BYTES = 4 * 1024 * 1024



@router.get("/api/skill-repo/file")
async def get_file(request: Request) -> Dict[str, Any]:
    """Return a single file's text content (Tailscale + passkey, path-jailed).

    ``path`` is relative to ``life_os_dir``; anything escaping that root
    (absolute paths, ``..`` traversal) is rejected — the jail is the whole
    security story here. Non-text / oversized files are refused.
    """
    cfg: WebappConfig = request.app.state.webapp_config
    rel = request.query_params.get("path", "")
    layout = LifeOsLayout.from_config(cfg)
    resolved = layout.resolve(rel)
    if resolved is None:
        raise HTTPException(status_code=400, detail="path escapes life_os_dir")
    if not resolved.is_file():
        raise HTTPException(status_code=404, detail="file not found")
    if resolved.suffix.lower() not in TEXT_SUFFIXES:
        raise HTTPException(status_code=415, detail="not a text file")
    try:
        raw = resolved.read_bytes()
    except OSError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    truncated = len(raw) > _MAX_FILE_BYTES
    content = raw[:_MAX_FILE_BYTES].decode("utf-8", errors="replace")
    await audit_off_loop(
        audit.audit_event,
        "lifeos_read", path=rel, bytes=len(raw), client=client_ip(request)
    )
    return {"path": rel, "name": resolved.name, "content": content, "truncated": truncated}


@router.get("/api/skill-repo/file/transcript")
async def get_file_transcript(request: Request) -> Dict[str, Any]:
    """One conversation log as Chat-pane transcript entries.

    Same gate and jail as the raw read above (the ``/api/skill-repo/file/``
    prefix is passkey-gated), narrowed like delete/rename to real logs under
    a skill's ``conversations/``. A capture with no parseable speaker turn
    answers ``available: false`` with ``reason: "no_turns"`` so the viewer
    can say so and offer the raw file instead of an empty conversation.
    """
    cfg: WebappConfig = request.app.state.webapp_config
    rel = request.query_params.get("path", "")
    layout = LifeOsLayout.from_config(cfg)
    resolved = layout.resolve(rel)
    if resolved is None:
        raise HTTPException(status_code=400, detail="path escapes life_os_dir")
    if not resolved.is_file():
        raise HTTPException(status_code=404, detail="file not found")
    if not layout.is_conversation_file(resolved):
        raise HTTPException(
            status_code=403, detail="only conversation logs have a transcript view"
        )
    try:
        with resolved.open("rb") as handle:
            raw = handle.read(_MAX_TRANSCRIPT_BYTES + 1)
    except OSError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    truncated = len(raw) > _MAX_TRANSCRIPT_BYTES
    parsed = life_os_capture.parse_capture(
        raw[:_MAX_TRANSCRIPT_BYTES].decode("utf-8", errors="replace")
    )
    await audit_off_loop(
        audit.audit_event,
        "lifeos_read", path=rel, bytes=len(raw), view="transcript",
        client=client_ip(request),
    )
    base = {"path": rel, "name": resolved.name, "agent": parsed["agent"]}
    if not parsed["entries"]:
        logger.info("ℹ️ Life OS capture has no parseable turns: %s", resolved.name)
        return {**base, "available": False, "reason": "no_turns", "entries": []}
    return {
        **base, "available": True, "entries": parsed["entries"],
        "truncated": truncated,
    }


@router.delete("/api/skill-repo/file")
async def delete_file(request: Request) -> Dict[str, Any]:
    """Delete a single **conversation log** (Tailscale + passkey, path-jailed).

    Deliberately narrow: only files under a skill's ``conversations/``
    directory can be deleted — never source files (``SKILL.md``,
    ``description.md``, …) or any other private dir. The path is jailed to
    ``life_os_dir`` first, then required to live under
    ``.claude/skills/<skill>/conversations/``. Used by the browser's
    edit-mode 🗑️ to declutter trial-run logs.

    Shares :func:`src.life_os.delete.delete_conversation` with the
    skill-scoped ``DELETE /api/skill-repo/skills/{id}/conversations`` so
    there is one routine for "delete a conversation everywhere it lives":
    this route also drops the matching Claude Code transcript, title and
    index rows instead of only unlinking the capture, and refuses a capture
    that is attached to a running session.
    """
    cfg: WebappConfig = request.app.state.webapp_config
    rel = request.query_params.get("path", "")
    layout = LifeOsLayout.from_config(cfg)
    resolved = layout.resolve(rel)
    if resolved is None:
        raise HTTPException(status_code=400, detail="path escapes life_os_dir")
    if not resolved.is_file():
        raise HTTPException(status_code=404, detail="file not found")
    if not layout.is_conversation_file(resolved):
        raise HTTPException(
            status_code=403,
            detail="only conversation logs can be deleted",
        )
    skill_id = Path(layout.rel(resolved)).parts[2]
    source = (await run_on(LIFE_OS_FILES, history_source(cfg).read, [resolved]))[0]
    if "revision" not in source:
        raise HTTPException(
            status_code=409,
            detail="Nothing was deleted: can't tell which Claude transcript this "
                   f"capture belongs to. {source['reason']}",
        )
    sid = str(source.get("sid", "")).lower()
    if sid:
        try:
            live = await run_on(SESSION_HOST, life_os_delete.live_conversations, cfg)
        except session_client.SessionHostError as exc:
            logger.warning("⚠️ Life OS delete: session host unavailable (%s)", exc)
            raise HTTPException(
                status_code=503,
                detail="Nothing was deleted: the session host can't be reached, so "
                       "it isn't known whether this conversation is open in a running session.",
            )
        if sid in live:
            raise HTTPException(
                status_code=409,
                detail="Nothing was deleted: this conversation is open in a running "
                       "session. Stop that session first.",
            )
    try:
        removed = await run_on(
            LIFE_OS_FILES, life_os_delete.delete_conversation, cfg, skill_id, resolved, source
        )
    except life_os_delete.ConversationDeleteError as exc:
        raise HTTPException(status_code=exc.status, detail=exc.message)
    await audit_off_loop(
        audit.audit_event, "lifeos_delete", path=rel, client=client_ip(request)
    )
    return {"deleted": rel, "removed": removed}


@router.post("/api/skill-repo/file/rename")
async def rename_file(request: Request) -> Dict[str, Any]:
    """Rename a single **conversation log**, keeping its date prefix.

    Body: ``{"path": <rel>, "slug": <new words>}`` (Tailscale + passkey,
    path-jailed). Same narrow guard as delete — only files under a skill's
    ``conversations/`` (never source files or the ``.gitkeep`` placeholder).
    The new name keeps the existing ``YYYY-MM-DD-HHMM-`` prefix and
    extension; only the slug after it is replaced (sanitised server-side, so
    a crafted slug can't traverse out). Refuses to clobber an existing file.
    """
    cfg: WebappConfig = request.app.state.webapp_config
    body = await maybe_json(request)
    rel = str(body.get("path") or "")
    slug = sanitize_slug(body.get("slug") or "")

    layout = LifeOsLayout.from_config(cfg)
    resolved = layout.resolve(rel)
    if resolved is None:
        raise HTTPException(status_code=400, detail="path escapes life_os_dir")
    if not resolved.is_file():
        raise HTTPException(status_code=404, detail="file not found")
    if not layout.is_conversation_file(resolved):
        raise HTTPException(
            status_code=403, detail="only conversation logs can be renamed"
        )
    if not slug:
        raise HTTPException(status_code=400, detail="name cannot be empty")

    target = resolved.with_name(renamed(resolved.name, slug))
    new_rel = rel_to_root(layout, target)
    if target == resolved:
        # Same slug — a no-op; report success without touching disk.
        return {"renamed": rel, "to": new_rel, "name": target.name}
    if target.exists():
        raise HTTPException(
            status_code=409, detail="a file with that name already exists"
        )
    try:
        resolved.rename(target)
    except OSError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    await run_on(LIFE_OS_FILES, life_os_index.reconcile_rename_sync, resolved, target.name, cfg)
    await audit_off_loop(
        audit.audit_event,
        "lifeos_rename", path=rel, to=new_rel, client=client_ip(request)
    )
    return {"renamed": rel, "to": new_rel, "name": target.name}

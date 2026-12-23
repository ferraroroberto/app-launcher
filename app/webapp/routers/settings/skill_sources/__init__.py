"""Skill sources beside Life OS: their skill lists and a launch with arguments.

    GET  /api/skill-sources                                  → each saved source and its skills
    POST /api/skill-sources/{source}/skills/{skill}/launch   → a session in the source's folder
                                                                (Tailscale + passkey)

Life OS keeps its own routes (``life_os.py``), with its conversations, recap and
calendar; a source here is a plain list of skills and the launch options. A
launch starts in the source's ``cwd`` with ``/<skill> <args>`` as the first
prompt, resolved from the live scan and never from the URL.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Dict, List

from fastapi import APIRouter, HTTPException, Request

from app.webapp.route_pools import LIFE_OS_FILES, run_on
from app.webapp.routers._helpers import (
    maybe_json,
    requested_launch_context,
    requested_launch_effort,
)
from app.webapp.routers.life_os.life_os import _skill_flags
from app.webapp.routers.life_os.life_os_spawn import (
    _resolve_launch_choice,
    _spawn_skill_session,
)
from src.life_os.skill_sources import (
    ArgsError,
    SkillSource,
    find_other_source,
    other_sources,
    validate_args,
)
from src.skill_repo.roots import skill_roots
from src.skill_repo.skills import Skill, scan_skills
from src.webapp_config import WebappConfig

logger = logging.getLogger(__name__)

router = APIRouter()


def _scan(source: SkillSource) -> List[Skill]:
    """The source's skills, or none when its folder is gone (the page shows it unavailable)."""
    root = Path(source.skills_dir)
    return scan_skills(root) if skill_roots(root) else []


def _skill_to_api(skill: Skill) -> Dict[str, Any]:
    return {
        "id": skill.id,
        "name": skill.name,
        "command": skill.command,
        "description": skill.description,
        "icon": skill.icon,
    }


def _sources_payload(cfg: WebappConfig) -> Dict[str, Any]:
    out = []
    for source in other_sources(cfg):
        skills = _scan(source)
        out.append({
            "id": source.id,
            "label": source.label,
            "available": (Path(source.skills_dir) / ".claude" / "skills").is_dir(),
            "skills": [_skill_to_api(s) for s in skills],
        })
    return {"sources": out}


@router.get("/api/skill-sources")
async def list_skill_sources(request: Request) -> Dict[str, Any]:
    """The saved skill sources beside Life OS, each with its skills (token-gated)."""
    cfg: WebappConfig = request.app.state.webapp_config
    # A boot read that walks every skill folder: off the event loop.
    return await run_on(LIFE_OS_FILES, _sources_payload, cfg)


@router.post("/api/skill-sources/{source_id}/skills/{skill_id}/launch")
async def launch_source_skill(source_id: str, skill_id: str, request: Request) -> Dict[str, Any]:
    """Launch a Claude or Codex session for a skill in a source beside Life OS.

    Body: ``{"mode": "pty"|"remote", "model": str, "args": str}``. ``args`` is
    one optional line, validated by :func:`src.life_os.skill_sources.validate_args`; a
    refusal is a 400 with its own message. cwd is the source's ``cwd``.
    """
    cfg: WebappConfig = request.app.state.webapp_config
    source = find_other_source(cfg, source_id)
    if source is None:
        raise HTTPException(status_code=404, detail=f"unknown skill source: {source_id}")
    cwd = Path(source.cwd)
    if not cwd.is_dir():
        raise HTTPException(
            status_code=400, detail=f"the working folder of {source.label} does not exist: {source.cwd}"
        )
    skill = next((s for s in _scan(source) if s.id == skill_id), None)
    if skill is None:
        raise HTTPException(status_code=404, detail=f"unknown skill: {skill_id}")

    body = await maybe_json(request)
    try:
        args = validate_args(body.get("args"))
    except ArgsError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    mode = str(body.get("mode") or "pty").strip().lower()
    agent, model = _resolve_launch_choice(body)
    effort = requested_launch_effort(body, agent, model)
    context = requested_launch_context(body, agent, model)
    # A Codex prompt names the SKILL.md by path; the source's folder is not the
    # session's cwd, so the path is absolute.
    flags = _skill_flags(
        cfg, agent, skill.skill_dir.as_posix(), skill.command, model, effort, context, args
    )
    logger.info(
        "ℹ️ skill source %s: launching %s in %s%s", source.id, skill.id, cwd,
        " with arguments" if args else "",
    )
    kind = "remote" if mode == "remote" else "pty"
    result = await _spawn_skill_session(
        cfg, request, cwd,
        flags=flags, name=skill.name, kind=kind, agent=agent, model=model, resume=False,
        audit_skill=f"{source.id}/{skill.id}", body=body, effort=effort,
    )
    return {"launched": skill.id, "source": source.id, **result}

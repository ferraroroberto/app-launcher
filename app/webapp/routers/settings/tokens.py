"""``/api/tokens`` — mint / list / revoke scoped API bearer tokens.

Backs the Settings tab's "API tokens" panel. The raw token appears
exactly once, in the mint response — only the salted hash is persisted
(see :mod:`src.auth.api_tokens`). Reachable only with full-scope auth: a
job-scoped token is rejected on these paths by the middleware's scope
gate before the routes run.

``/api/delegate-token`` is the same panel's one regenerate / off control for
the delegate token (:mod:`src.auth.delegate_token`). Its own allow-list keeps it off
these paths, so only full access can change it.

Every write (mint, revoke, regenerate, turn off) also steps up: this PC itself, or
a tailnet device with its passkey unlocked, never the public tunnel on a bearer alone.
"""

from __future__ import annotations

import json
import logging
from typing import Any, Dict

from fastapi import APIRouter, Depends, HTTPException, Request

from app.webapp.routers._helpers import maybe_json
from src.auth import api_tokens, delegate_token
from src.jobs.registry.config import get_by_id, load_jobs
from src.middleware import is_pc_itself, terminal_http_gate
from src.webapp_config import update_webapp_config

logger = logging.getLogger(__name__)
router = APIRouter()


def require_passkey_step_up(request: Request) -> None:
    """Refuse a mint, regenerate or revoke unless this PC itself, or the tailnet and a passkey.

    A stolen bearer must not be enough to mint a replacement that outlives its
    own revocation, so every write on this panel steps up like the other
    credential-grade settings; the reads stay on the bearer.
    """
    client_host = request.client.host if request.client else ""
    if is_pc_itself(client_host, request.headers):
        return
    refused = terminal_http_gate(request, level="passkey")
    if refused is not None:
        detail = json.loads(bytes(refused.body)).get("detail", "access change refused")
        logger.warning("⚠️ access change refused for %s: %s", client_host, detail)
        raise HTTPException(status_code=refused.status_code, detail=detail)


def _persist(request: Request, tokens: list) -> None:
    """Write the token list through the config store and refresh app state."""
    new_cfg = update_webapp_config(api_tokens=tokens)
    request.app.state.webapp_config = new_cfg


@router.get("/api/tokens")
async def list_tokens(request: Request) -> Dict[str, Any]:
    cfg = request.app.state.webapp_config
    return {
        "tokens": [t.public_dict() for t in api_tokens.parse_tokens(cfg.api_tokens)]
    }


@router.post("/api/tokens", dependencies=[Depends(require_passkey_step_up)])
async def mint_token(request: Request) -> Dict[str, Any]:
    """Mint a token. Body: ``{label, jobs: [ids]}`` or ``{label, scope: "*"}``.

    The response's ``token`` field is the only time the raw value exists —
    the UI shows it once with a copy button, then it is gone.
    """
    body = await maybe_json(request)
    label = str(body.get("label") or "").strip()
    if not label:
        raise HTTPException(status_code=400, detail="label is required")

    scope: Any
    if body.get("scope") == "*":
        scope = "*"
    else:
        raw_jobs = body.get("jobs")
        if not isinstance(raw_jobs, list) or not raw_jobs:
            raise HTTPException(
                status_code=400,
                detail='either scope "*" or a non-empty jobs list is required',
            )
        registry = load_jobs()
        job_ids = []
        for entry in raw_jobs:
            job_id = str(entry or "").strip()
            if not job_id or get_by_id(registry, job_id) is None:
                raise HTTPException(
                    status_code=400, detail=f"unknown job {job_id!r}"
                )
            if job_id not in job_ids:
                job_ids.append(job_id)
        scope = {"jobs": job_ids}

    record, raw = api_tokens.mint_token(label, scope)
    cfg = request.app.state.webapp_config
    tokens = list(cfg.api_tokens or []) + [record]
    _persist(request, tokens)
    logger.info(f"🔑 minted API token {record['id']} ({label!r}, scope={scope!r})")
    public = api_tokens.parse_tokens([record])[0].public_dict()
    return {"token": raw, **public}


@router.delete("/api/tokens/{token_id}", dependencies=[Depends(require_passkey_step_up)])
async def revoke_token(token_id: str, request: Request) -> Dict[str, Any]:
    cfg = request.app.state.webapp_config
    tokens = list(cfg.api_tokens or [])
    remaining = [
        t for t in tokens if not (isinstance(t, dict) and t.get("id") == token_id)
    ]
    if len(remaining) == len(tokens):
        raise HTTPException(status_code=404, detail=f"unknown token {token_id}")
    _persist(request, remaining)
    logger.info(f"🗑️ revoked API token {token_id}")
    return {"revoked": token_id}


@router.get("/api/delegate-token")
async def get_delegate_token(request: Request) -> Dict[str, Any]:
    cfg = request.app.state.webapp_config
    return delegate_token.public_dict(cfg.delegate_token)


@router.post("/api/delegate-token", dependencies=[Depends(require_passkey_step_up)])
async def regenerate_delegate_token(request: Request) -> Dict[str, Any]:
    """Turn the delegate token on, or replace it: the old value stops at once.

    The response's ``token`` is the only time the raw value exists.
    """
    record, raw = delegate_token.mint()
    request.app.state.webapp_config = update_webapp_config(delegate_token=record)
    logger.info("🔑 delegate token regenerated")
    return {"token": raw, **delegate_token.public_dict(record)}


@router.delete("/api/delegate-token", dependencies=[Depends(require_passkey_step_up)])
async def disable_delegate_token(request: Request) -> Dict[str, Any]:
    request.app.state.webapp_config = update_webapp_config(delegate_token={})
    logger.info("🗑️ delegate token turned off")
    return delegate_token.public_dict({})

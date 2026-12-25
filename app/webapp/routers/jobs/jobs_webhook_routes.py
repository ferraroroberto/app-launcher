"""``POST /api/jobs/{job_id}/hook`` — webhook trigger.

Split off ``app/webapp/routers/jobs/jobs.py`` (a single-file god-router
candidate flagged by ``/codebase-audit``). Mounted into the parent
``jobs.router`` via ``include_router`` so ``app/webapp/server.py``
keeps registering a single ``jobs.router`` unchanged.
"""

from __future__ import annotations

import json
import logging
from typing import Any

from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import JSONResponse

from app.webapp.routers.jobs.jobs_run import admit_and_spawn_http
from src import jobs as jobs_mod
from src.jobs.registry.argv import compose_argv
from src.jobs.registry.config import get_by_id, load_jobs
from src.jobs.run.webhook import (
    event_allowed,
    resolve_mapping,
    resolve_secret,
    verify_webhook,
)
from src.safe_files.safe_body import limited_body
from src.webhook_replay import REPLAYED, STORE_FULL

#: The largest delivery the webhook providers send.
MAX_WEBHOOK_BYTES = 25 * 1024 * 1024

logger = logging.getLogger(__name__)
router = APIRouter()

# A repeat is a conflict with a delivery already accepted; a full id store is the server's
# state, not the caller's request. Every other refusal (no id, no timestamp, stale, from the
# future) is a request the sender must correct, so it keeps 400.
_REPLAY_STATUS = {REPLAYED: 409, STORE_FULL: 503}


@router.post("/api/jobs/{job_id}/hook")
async def run_job_webhook(job_id: str, request: Request) -> Response:
    """Fire a job from an external service.

    Authenticated by the job's own ``webhook.provider`` signature — never
    the bearer token (see ``src.middleware.is_webhook_hook_path``),
    so this URL is safe to hand to a third party in plaintext. Anything
    that fails signature/shape verification writes **no run record** — only
    a verified fire ever touches disk.
    """
    cfg = load_jobs()
    job = get_by_id(cfg, job_id)
    if job is None or job.webhook is None:
        raise HTTPException(
            status_code=404, detail="unknown job or no webhook configured"
        )

    body = await limited_body(request, MAX_WEBHOOK_BYTES)
    try:
        secret = resolve_secret(job.webhook.secret, request.app.state.webapp_config)
    except ValueError:
        logger.warning(f"⚠️  webhook {job_id}: secret reference did not resolve")
        raise HTTPException(status_code=401, detail="invalid signature")

    headers = {k.lower(): v for k, v in request.headers.items()}
    if not verify_webhook(job.webhook, secret, body, headers):
        raise HTTPException(status_code=401, detail="invalid signature")

    event_header = headers.get("x-github-event")
    if not event_allowed(job.webhook, event_header):
        return Response(status_code=204)

    try:
        payload = json.loads(body) if body else {}
    except json.JSONDecodeError:
        payload = {}

    mapped = resolve_mapping(payload, job.webhook.mapping)
    try:
        compose_argv(job, mapped)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    # After the signature, the event filter and the mapping check, so only a delivery that would
    # run spends its id; a refused one names its own reason.
    verdict = request.app.state.webhook_replay.check(job_id, job.webhook, headers)
    if verdict is not None and not verdict.ok:
        logger.warning(f"⚠️  webhook {job_id}: delivery refused ({verdict.reason})")
        raise HTTPException(
            status_code=_REPLAY_STATUS.get(verdict.reason, 400),
            detail=f"refused: {verdict.reason}",
        )

    def _persist_webhook_payload(run_dir: Any) -> None:
        jobs_mod.write_webhook_payload(
            run_dir,
            provider=job.webhook.provider,
            event=event_header,
            headers=headers,
            payload=payload,
        )

    result = await admit_and_spawn_http(
        job,
        cfg,
        mapped,
        "webhook",
        extra_run_meta={"trigger_source": f"webhook:{job.webhook.provider}"},
        on_run_dir=_persist_webhook_payload,
    )
    return JSONResponse(content=result)

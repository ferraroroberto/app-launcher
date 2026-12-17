"""Artifacts, pinning, and live output for Jobs-tab run records."""

from __future__ import annotations

import asyncio

from fastapi import APIRouter, HTTPException, Request, WebSocket
from fastapi.responses import FileResponse
from starlette.websockets import WebSocketDisconnect

from app.webapp.route_pools import JOBS_FILES, run_on
from app.webapp.routers._helpers import known_run_dir, maybe_json
from src import jobs as jobs_mod
from src.middleware import (
    credential_accepted,
    is_pc_itself,
    trust,
)

router = APIRouter()


@router.put("/api/jobs/{job_id}/runs/{run_id}")
async def update_job_run(job_id: str, run_id: str, request: Request) -> dict:
    """Update the keep-forever flag on one canonical run record."""
    run_dir = known_run_dir(job_id, run_id)
    if run_dir is None:
        raise HTTPException(status_code=404, detail="unknown job or run")
    body = await maybe_json(request)
    if set(body) != {"pinned"} or not isinstance(body.get("pinned"), bool):
        raise HTTPException(status_code=400, detail="body must be {pinned: bool}")
    await run_on(JOBS_FILES, jobs_mod.write_run_json, run_dir, pinned=body["pinned"])
    record = await run_on(JOBS_FILES, jobs_mod.read_run, run_dir)
    record.setdefault("run_id", run_id)
    return {"run": record}


@router.get("/api/jobs/{job_id}/runs/{run_id}/artifacts/{filename:path}")
async def download_job_artifact(job_id: str, run_id: str, filename: str) -> FileResponse:
    """Serve one artifact while keeping resolution strictly inside its run."""
    run_dir = known_run_dir(job_id, run_id)
    if run_dir is None:
        raise HTTPException(status_code=404, detail="unknown job or run")
    base = (run_dir / "artifacts").resolve()
    candidate = (base / filename).resolve()
    try:
        candidate.relative_to(base)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="invalid artifact path") from exc
    # The API contract is a filename, not an arbitrary nested path. Keeping
    # direct children only makes the jail obvious and matches list_artifacts.
    if candidate.parent != base:
        raise HTTPException(status_code=400, detail="invalid artifact path")
    if not candidate.is_file():
        raise HTTPException(status_code=404, detail="artifact not found")
    return FileResponse(candidate, filename=candidate.name)


@router.websocket("/api/jobs/{job_id}/runs/{run_id}/stream")
async def stream_job_run(websocket: WebSocket, job_id: str, run_id: str) -> None:
    """Send one output snapshot, incremental chunks, then final status."""
    await websocket.accept()
    cfg = websocket.app.state.webapp_config
    client_host = websocket.client.host if websocket.client else ""
    # Starlette middleware never sees a WebSocket handshake, so the HTTP
    # choke point's gate is re-applied inline here. Go through the shared
    # helpers rather than keeping a local copy of the rule: `is_pc_itself`
    # declines to treat a proxy-forwarded request as the PC however its
    # client address happens to resolve, and `credential_accepted` honours
    # both credential classes with the scope re-checked per request; with
    # no credential configured it accepts nothing, so remote access is off. Same credential leg `sessions.proxy_session_ws`
    # runs — that socket is terminal-grade and adds Tailscale + passkey legs
    # on top; this one is not, so the shape it owes is the HTTP choke point's.
    # The shared contract is pinned by tests/api/webapp/test_ws_gate_contract.py.
    if is_pc_itself(client_host, websocket.headers):
        if trust.from_another_site(websocket.headers):
            await websocket.close(code=4403, reason="refuses another site's page")
            return
    else:
        presented = websocket.query_params.get("token", "").strip()
        if not credential_accepted(cfg, presented, "GET", websocket.url.path):
            await websocket.close(
                code=4401, reason="missing or invalid bearer token"
            )
            return
    run_dir = known_run_dir(job_id, run_id)
    if run_dir is None:
        await websocket.close(code=4404, reason="unknown job or run")
        return

    output_path = run_dir / "output.log"
    offset = 0
    first = True
    live_statuses = {"queued", "pending", "running"}
    try:
        while True:
            record = await run_on(JOBS_FILES, jobs_mod.read_run, run_dir)
            status = str(record.get("status") or "pending")
            try:
                size = output_path.stat().st_size if output_path.is_file() else 0
            except OSError:
                size = 0
            if first or size < offset:
                snapshot = await run_on(JOBS_FILES, jobs_mod.read_output_tail, run_dir)
                await websocket.send_json(
                    {"type": "snapshot", "output": snapshot, "status": status}
                )
                offset = size
                first = False
            elif size > offset:
                length = size - offset

                def _read_delta() -> bytes:
                    with output_path.open("rb") as handle:
                        handle.seek(offset)
                        return handle.read(length)

                delta = await run_on(JOBS_FILES, _read_delta)
                offset = size
                if delta:
                    await websocket.send_json(
                        {
                            "type": "chunk",
                            "output": delta.decode("utf-8", errors="replace"),
                            "status": status,
                        }
                    )
            if status not in live_statuses:
                await websocket.send_json({"type": "status", "status": status})
                await websocket.close(code=1000)
                return
            await asyncio.sleep(0.1)
    except (OSError, RuntimeError, WebSocketDisconnect):
        return

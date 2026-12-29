"""Settings › Security › Voice connector: its switches, URLs, armed window
and recent calls.

    GET  /api/voice-connector         {enabled, state, problems, vendors: [...], calls, calls_readable, armed}
    POST /api/voice-connector/switch  {target: "master" | <vendor> | "domain:<name>" | "notify:<kind>" | "telegram" | "telegram:<chat>", on: bool} -> {target, on, confirmed, problems}
    POST /api/voice-connector/arm     -> {armed, seconds_left, armed_until}
    POST /api/voice-connector/disarm  -> {armed, seconds_left, armed_until}
    POST /api/voice-connector/settings {key, value} -> {key, value, problems}
    POST /api/voice-connector/batching-off -> {on: false}
    GET  /api/voice-connector/memory  -> {notes: [{id, text, created}], max_notes, max_chars}
    POST /api/voice-connector/memory  {text} -> the saved note
    POST /api/voice-connector/memory/delete {id} -> the deleted note
    GET  /api/voice-connector/telegram/chats -> {chats: [{name, kind}]}, the switched-on ones
    POST /api/voice-connector/telegram/send {chat, text} -> {chat, length}

The work is :mod:`src.voice_connector.standing.switches` and
:mod:`src.voice_connector.guard.armed`. A switch publishes or withdraws an endpoint
that can read every session, and arming lets it type into one, so those paths
carry the passkey gate (``src/middleware/routes.py``): this PC, or a tailnet
device that has passed its passkey, never the public tunnel. The connector
itself calls from this PC, so an arm or disarm that declares the voice origin
is refused here as well as being outside its client's route list. The read
takes the bearer middleware like every ``/api/*`` route, and runs only when
the sheet opens: nothing polls it. The Access audience and the owner account
come back masked unless the caller could also edit them.

The memory routes read and change the owner's standing notes
(:mod:`src.voice_connector.standing.memory`), which every voice assistant hears as
the owner's own words, so all three carry the passkey and refuse a request
that declares the voice origin: the connector changes notes only through its
own held ``remember`` and ``forget``.
"""

from __future__ import annotations

from typing import Any, Dict

from fastapi import APIRouter, HTTPException, Request

from app.webapp.route_pools import APP_PROBES, MISC_FILES, OUTBOUND, run_on
from app.webapp.routers._helpers import maybe_json
from src.middleware import is_pc_itself, terminal_http_gate
from src.safe_files.safe_redact import redact
from src.usage import origin as usage_origin
from src.voice_connector.answers import VoiceToolError
from src.voice_connector.guard import armed, batching
from src.voice_connector.standing import memory, switches, telegram_chats
from src.webapp_config import WebappConfig, update_webapp_config

router = APIRouter()


def _may_edit(request: Request) -> bool:
    """Would this caller pass the gate on an edit: the PC itself, or a tailnet
    device holding a passkey token? Anyone else reads the identity fields masked."""
    client_host = request.client.host if request.client else ""
    if is_pc_itself(client_host, request.headers):
        # security-exempt: it only decides whether a read shows the identity fields unmasked, and another site's page cannot read the response; every write is refused from another site by BearerTokenMiddleware's loopback leg and carries the passkey gate
        return True
    return terminal_http_gate(request, level="passkey") is None


@router.get("/api/voice-connector")
async def voice_connector_state(request: Request) -> Dict[str, Any]:
    cfg: WebappConfig = request.app.state.webapp_config
    reveal = _may_edit(request)
    state = await run_on(MISC_FILES, switches.describe, cfg.voice_connector, reveal_identity=reveal)
    return {**state, "telegram": telegram_chats.describe(cfg), "armed": await run_on(MISC_FILES, armed.describe)}


def _refuse_the_connector(request: Request) -> None:
    """403 for a request that says it comes from the voice connector: the
    connector must never open or close its own window."""
    if usage_origin.declared(request.headers) == "voice":
        raise HTTPException(status_code=403, detail="the voice connector cannot change this itself")


@router.post("/api/voice-connector/arm")
async def voice_connector_arm(request: Request) -> Dict[str, Any]:
    _refuse_the_connector(request)
    return await run_on(MISC_FILES, armed.arm)


@router.post("/api/voice-connector/disarm")
async def voice_connector_disarm(request: Request) -> Dict[str, Any]:
    _refuse_the_connector(request)
    return await run_on(MISC_FILES, armed.disarm)


@router.post("/api/voice-connector/batching-off")
async def voice_connector_batching_off(request: Request) -> Dict[str, Any]:
    """Turn batch confirm off: the quick off the voice tool
    ``turn_off_batching`` calls, and so the one switch route the connector
    may reach. It only takes power away, so it needs no passkey; turning it
    back on is the Settings switch's, through ``POST /api/config``."""

    def turn_off() -> None:
        request.app.state.webapp_config = update_webapp_config(**{batching.SETTING: False})

    await run_on(MISC_FILES, turn_off)
    return {"on": False}


@router.post("/api/voice-connector/switch")
async def voice_connector_switch(request: Request) -> Dict[str, Any]:
    body = await maybe_json(request)
    target, on = body.get("target"), body.get("on")
    if not isinstance(target, str) or not isinstance(on, bool):
        raise HTTPException(status_code=422, detail="target must be a name and on must be true or false")
    cfg: WebappConfig = request.app.state.webapp_config

    def save(block: Dict[str, Any]) -> None:
        request.app.state.webapp_config = update_webapp_config(voice_connector=block)

    try:
        return await run_on(APP_PROBES, switches.apply, cfg.voice_connector, target, on, save)
    except switches.SwitchError as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc)) from exc


@router.post("/api/voice-connector/settings")
async def voice_connector_setting(request: Request) -> Dict[str, Any]:
    """Set one setup field: its port, Access values, owner, reply timeout,
    log retention or the Show intermediate steps switch. The connector itself may not change how it is reached or
    who it trusts, so a voice-origin request is refused."""
    _refuse_the_connector(request)
    body = await maybe_json(request)
    key = body.get("key")
    if not isinstance(key, str):
        raise HTTPException(status_code=422, detail="key must be a setting name")
    cfg: WebappConfig = request.app.state.webapp_config

    def save(block: Dict[str, Any]) -> None:
        request.app.state.webapp_config = update_webapp_config(voice_connector=block)

    try:
        return await run_on(MISC_FILES, switches.save_setting, cfg.voice_connector, key, body.get("value"), save)
    except switches.SwitchError as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc)) from exc


@router.get("/api/voice-connector/telegram/chats")
async def voice_connector_telegram_chats(request: Request) -> Dict[str, Any]:
    found = telegram_chats.reachable(request.app.state.webapp_config)
    return {"chats": [{"name": c.name, "kind": c.kind} for c in found]}


@router.post("/api/voice-connector/telegram/send")
async def voice_connector_telegram_send(request: Request) -> Dict[str, Any]:
    """Send one confirmed message; the switches, the length and the rate are
    checked here, whatever the connector checked before."""
    body = await maybe_json(request)
    cfg: WebappConfig = request.app.state.webapp_config
    try:
        return await run_on(OUTBOUND, telegram_chats.send, cfg, body.get("chat"), body.get("text"))
    except telegram_chats.SendError as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc)) from exc


@router.get("/api/voice-connector/memory")
async def voice_connector_memory(request: Request) -> Dict[str, Any]:
    _refuse_the_connector(request)
    try:
        items = await run_on(MISC_FILES, memory.notes)
    except memory.MemoryUnreadable as exc:
        raise HTTPException(status_code=503, detail=redact(exc)) from exc
    return {"notes": items, "max_notes": memory.MAX_NOTES, "max_chars": memory.MAX_CHARS}


@router.post("/api/voice-connector/memory")
async def voice_connector_memory_add(request: Request) -> Dict[str, Any]:
    _refuse_the_connector(request)
    body = await maybe_json(request)
    try:
        return await run_on(MISC_FILES, memory.add, body.get("text"))
    except memory.MemoryUnreadable as exc:
        raise HTTPException(status_code=503, detail=redact(exc)) from exc
    except VoiceToolError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post("/api/voice-connector/memory/delete")
async def voice_connector_memory_delete(request: Request) -> Dict[str, Any]:
    _refuse_the_connector(request)
    body = await maybe_json(request)
    note_id = body.get("id")
    if not isinstance(note_id, str):
        raise HTTPException(status_code=422, detail="id must be a note's id")
    try:
        return await run_on(MISC_FILES, memory.remove, note_id)
    except memory.MemoryUnreadable as exc:
        raise HTTPException(status_code=503, detail=redact(exc)) from exc
    except VoiceToolError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

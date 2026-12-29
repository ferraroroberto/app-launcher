"""Voice-dictation, screenshot-OCR, and hub read-aloud proxy endpoints.

Split off ``app/webapp/routers/sessions/sessions.py`` (a single-file god-router
candidate flagged by ``/codebase-audit``) — mounted into the parent
``sessions.router`` via ``include_router`` so ``app/webapp/server.py``
still registers one ``sessions.router``, the same pattern
``app.webapp.routers.jobs.jobs`` uses for its own webhook/run-store split.
"""

from __future__ import annotations

import logging
from typing import Any, Dict, List

import httpx
from fastapi import APIRouter, File, HTTPException, Request, UploadFile
from starlette.responses import StreamingResponse

from app.webapp.route_pools import SERVICE_CALLS, run_on
from app.webapp.routers._helpers import audit_off_loop, client_ip, maybe_json
from src import audit
from src.clients import hub_url
from src.clients import llm as llm_client
from src.clients import photo_ocr as photo_ocr_client
from src.clients import tts as tts_client
from src.clients import voice as voice_client
from src.safe_files.safe_body import limited_body, limited_upload
from src.safe_files.safe_redact import redact
from src.webapp_config import WebappConfig

#: The largest photo or screenshot of a document.
MAX_SHOT_BYTES = 32 * 1024 * 1024

#: The largest recording a page sends: hours of compressed speech.
MAX_AUDIO_BYTES = 200 * 1024 * 1024

logger = logging.getLogger(__name__)
router = APIRouter()


def _voice_base(request: Request) -> str:
    """Return the configured voice-transcriber base URL or 503."""
    cfg: WebappConfig = request.app.state.webapp_config
    base = (cfg.voice_transcriber_url or "").strip()
    if not base:
        raise HTTPException(
            status_code=503,
            detail="voice dictation is disabled (voice_transcriber_url unset)",
        )
    return base


@router.post("/api/transcribe/sessions")
async def transcribe_create(request: Request) -> Dict[str, Any]:
    """Create a streamed dictation session (Tailscale-only + passkey)."""
    base = _voice_base(request)
    language = (request.query_params.get("language") or "").strip() or None
    try:
        result = await run_on(SERVICE_CALLS, voice_client.create_session, base, language)
    except voice_client.VoiceTranscriberError as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc))
    await audit_off_loop(
        audit.audit_event, "transcribe_create", client=client_ip(request)
    )
    return result


@router.post("/api/transcribe/sessions/{vid}/chunk")
async def transcribe_chunk(vid: str, request: Request) -> Dict[str, Any]:
    """Forward one raw audio chunk to a streamed session."""
    base = _voice_base(request)
    content = await limited_body(request, MAX_AUDIO_BYTES)
    if not content:
        return {"session_id": vid, "raw_bytes": 0}
    content_type = request.headers.get("content-type") or "audio/webm"
    try:
        result = await run_on(
            SERVICE_CALLS, voice_client.send_chunk, base, vid, content, content_type
        )
    except voice_client.VoiceTranscriberError as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc))
    return result


@router.post("/api/transcribe/sessions/{vid}/finish")
async def transcribe_finish(vid: str, request: Request) -> Dict[str, Any]:
    """Close a streamed session and return the canonical transcript."""
    base = _voice_base(request)
    language = (request.query_params.get("language") or "").strip() or None
    try:
        result = await run_on(SERVICE_CALLS, voice_client.finish, base, vid, language)
    except voice_client.VoiceTranscriberError as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc))
    await audit_off_loop(
        audit.audit_event,
        "transcribe_finish", silent=bool(result.get("silent")), client=client_ip(request)
    )
    return result


@router.get("/api/transcribe/sessions/{vid}/events")
async def transcribe_events(vid: str, request: Request) -> StreamingResponse:
    """Proxy the voice-transcriber's rolling-partial SSE stream.

    ``EventSource`` can't set headers, so the bearer + passkey ``tt`` ride
    the query string (both gates read query params). The upstream stream is
    forwarded chunk-for-chunk so partials reach the phone live; buffering is
    disabled so a proxy can't hold events back.
    """
    base = _voice_base(request)
    url = voice_client.events_url(base, vid)

    async def _pump():
        try:
            # A partial-transcript stream stays open as long as the dictation does,
            # so a read deadline would cut a live stream.
            # security-exempt: voice-transcriber serves a self-signed cert with no CA to check it against, as in src/clients/voice.py
            async with httpx.AsyncClient(verify=False, timeout=None) as client:  # noqa: S113
                # security-exempt: url is the owner's voice_transcriber_url setting plus a session id the transcriber minted, never a request-supplied host
                async with client.stream("GET", url) as upstream:
                    if upstream.status_code >= 400:
                        yield (
                            f"event: error\ndata: upstream HTTP "
                            f"{upstream.status_code}\n\n"
                        ).encode()
                        return
                    async for chunk in upstream.aiter_raw():
                        if chunk:
                            yield chunk
        except httpx.HTTPError as exc:
            logger.debug(f"transcribe SSE proxy {vid} ended: {exc}")
            yield b"event: error\ndata: voice-transcriber unreachable\n\n"

    return StreamingResponse(
        _pump(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@router.post("/api/transcribe")
async def transcribe_single_shot(
    request: Request, file: UploadFile = File(...)
) -> Dict[str, Any]:
    """Single-shot transcription fallback for the compose bar.

    The streamed path is preferred for live partials; this remains
    the no-streaming fallback. The phone records audio and POSTs it here;
    the webapp proxies the blob to the voice-transcriber over loopback and
    returns the transcript for review in the compose textarea.
    """
    base = _voice_base(request)
    language = (request.query_params.get("language") or "").strip() or None
    content = await limited_upload(file, MAX_AUDIO_BYTES)
    if not content:
        raise HTTPException(status_code=400, detail="empty recording")
    try:
        result = await run_on(
            SERVICE_CALLS, voice_client.transcribe,
            base,
            file.filename or "recording.webm",
            content,
            file.content_type or "audio/webm",
            language,
        )
    except voice_client.VoiceTranscriberError as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc))
    await audit_off_loop(
        audit.audit_event,
        "transcribe",
        bytes=len(content),
        silent=bool(result.get("silent")),
        client=client_ip(request),
    )
    return result


def _photo_ocr_base(request: Request) -> str:
    """Return the OCR app's configured base URL or 503."""
    cfg: WebappConfig = request.app.state.webapp_config
    base = (cfg.photo_ocr_url or "").strip()
    if not base:
        raise HTTPException(
            status_code=503,
            detail="screenshot OCR is disabled (photo_ocr_url unset)",
        )
    return base


@router.post("/api/ocr")
async def ocr_screenshot(
    request: Request, files: List[UploadFile] = File(...)
) -> Dict[str, Any]:
    """Single-shot screenshot OCR for the compose bar.

    The phone captures one or more screenshots and POSTs them here; the
    webapp proxies the images to the sibling OCR app over loopback (its
    consumable ``POST /api/extract``) and returns the extracted text for
    review in the compose textarea — the pixel counterpart to
    ``/api/transcribe``. Multiple shots of one document are collated into a
    single deduplicated text by the OCR app (its whole point). Model/prompt
    are left unset so the OCR app's own configured defaults apply.
    """
    base = _photo_ocr_base(request)
    model = (request.query_params.get("model") or "").strip() or None
    prompt_id = (request.query_params.get("prompt_id") or "").strip() or None
    blobs = []
    for upload in files:
        content = await limited_upload(upload, MAX_SHOT_BYTES)
        if content:
            blobs.append(
                (
                    upload.filename or "screenshot.png",
                    content,
                    upload.content_type or "image/png",
                )
            )
    if not blobs:
        raise HTTPException(status_code=400, detail="empty image")
    try:
        result = await run_on(
            SERVICE_CALLS, photo_ocr_client.extract, base, blobs, model, prompt_id
        )
    except photo_ocr_client.PhotoOcrError as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc))
    await audit_off_loop(
        audit.audit_event,
        "ocr",
        images=len(blobs),
        bytes=sum(len(b[1]) for b in blobs),
        chars=int(result.get("chars") or 0),
        client=client_ip(request),
    )
    return result


def _tts_base(request: Request) -> str:
    """Return the local-llm-hub base URL, or 503 saying whether it is off or unknown."""
    cfg: WebappConfig = request.app.state.webapp_config
    hub = hub_url.endpoint(cfg)
    if hub.source == hub_url.SOURCE_OFF:
        raise HTTPException(status_code=503, detail="hub read-aloud is disabled (Local hub is off)")
    if not hub.url:
        raise HTTPException(status_code=503, detail=f"hub address unknown: {hub.reason}")
    return hub.url


@router.get("/api/tts/health")
async def tts_health(request: Request) -> Dict[str, Any]:
    """Is the hub's high-quality read-aloud voice reachable right now?

    The 🔊 button uses this to decide whether to route through the hub or fall
    back to the on-device Web Speech voice. Degrades to ``available: False``
    (never an error) when the hub is unconfigured or down, so the button is
    always safe to gate on it.
    """
    cfg: WebappConfig = request.app.state.webapp_config
    base = hub_url.base_url(cfg)
    if not base:
        return {"available": False}
    try:
        ok = await run_on(SERVICE_CALLS, tts_client.health, base)
    except tts_client.TtsError as exc:
        logger.debug(f"tts health probe failed: {exc}")
        return {"available": False}
    return {"available": bool(ok)}


@router.post("/api/tts/speak")
async def tts_speak(request: Request) -> StreamingResponse:
    """Stream the read-aloud reply as headerless PCM16 from the hub.

    Body is JSON ``{text, voice?, speed?}``. The webapp forwards it to the
    hub's OpenAI-shape ``POST /v1/audio/speech`` with ``response_format="pcm"``
    + ``stream_format="audio"`` and Orpheus as the default model, then streams
    the raw PCM16 bytes to the browser as they synthesize — the client plays
    them through the Web Audio API for low time-to-first-audio. The hub's
    ``X-Sample-Rate`` is forwarded so the client knows the PCM rate. PCM (not
    WAV) because the hub's streaming WAV uses an open-ended RIFF header an
    ``<audio>`` element can't play progressively. Carries the
    terminal's Tailscale-only + passkey gate (the reply text is terminal
    content).
    """
    base = _tts_base(request)
    body = await maybe_json(request)
    text = str(body.get("text") or "").strip()
    if not text:
        raise HTTPException(status_code=400, detail="empty text")
    voice = (str(body.get("voice") or "").strip()) or None
    speed = body.get("speed")
    payload = tts_client.build_speech_payload(
        text, voice=voice, speed=speed if isinstance(speed, (int, float)) else None
    )
    upstream_url = tts_client.speech_url(base)

    # Open the upstream stream first so the hub's X-Sample-Rate header can be
    # forwarded on the response (it must be set before streaming begins). This
    # mirrors the hub's own /v1/audio/speech streaming proxy.
    # The speech stream's length follows the text, so a read deadline would cut
    # a long reply short.
    client = httpx.AsyncClient(timeout=None)  # noqa: S113
    # security-exempt: upstream_url is the owner's local-llm-hub address from hub_url.endpoint (config or the Settings switch), never a request value
    stream_cm = client.stream(
        "POST", upstream_url, json=payload, headers=llm_client.client_headers("tts-speak")
    )
    try:
        upstream = await stream_cm.__aenter__()
    except httpx.HTTPError as exc:
        await client.aclose()
        raise HTTPException(status_code=502, detail=f"tts upstream error: {redact(exc)}")
    if upstream.status_code >= 400:
        await upstream.aread()
        await stream_cm.__aexit__(None, None, None)
        await client.aclose()
        raise HTTPException(
            status_code=502, detail=f"tts hub HTTP {upstream.status_code}"
        )
    sample_rate = upstream.headers.get("x-sample-rate", "24000")

    async def _forward():
        try:
            async for chunk in upstream.aiter_bytes():
                if chunk:
                    yield chunk
        except httpx.HTTPError as exc:
            logger.debug(f"tts speak proxy ended: {exc}")
        finally:
            await stream_cm.__aexit__(None, None, None)
            await client.aclose()

    await audit_off_loop(
        audit.audit_event, "tts_speak", chars=len(text), client=client_ip(request)
    )
    return StreamingResponse(
        _forward(),
        media_type="audio/L16",
        headers={
            "Cache-Control": "no-store",
            "X-Accel-Buffering": "no",
            "X-Sample-Rate": str(sample_rate),
        },
    )


@router.post("/api/tts/summarize")
async def tts_summarize(request: Request) -> Dict[str, Any]:
    """Summarize the agent's last reply for hands-free / driving listening.

    Body is JSON ``{text}``. Forwards it to the hub's ``claude-haiku-4-5`` with
    a driving-mode prompt (the essence + any decision to take) and returns
    ``{summary}``; the client then reads the summary aloud through the same
    voice path as ``/api/tts/speak``. Carries the terminal's Tailscale-only +
    passkey gate (the input text is the agent's reply — terminal content).
    """
    base = _tts_base(request)
    body = await maybe_json(request)
    text = str(body.get("text") or "").strip()
    if not text:
        raise HTTPException(status_code=400, detail="empty text")
    try:
        summary = await run_on(SERVICE_CALLS, llm_client.summarize, base, text, feature="tts-summary")
    except llm_client.LlmError as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc))
    await audit_off_loop(
        audit.audit_event,
        "tts_summarize",
        chars=len(text),
        summary_chars=len(summary),
        client=client_ip(request),
    )
    return {"summary": summary}

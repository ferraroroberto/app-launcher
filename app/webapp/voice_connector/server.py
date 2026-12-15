"""The voice connector: an MCP server a vendor's voice mode calls.

Bound to ``127.0.0.1`` only; the public path is a Cloudflare tunnel hostname
routed to this port, behind a Cloudflare Access application
(docs/voice-connector.md). Every request, whatever its path, first passes
:class:`AccessGate`, which checks Access's signed token; only then is the path
routed. There is no unauthenticated route, not even a health check.

Routes, one per vendor switched on in the ``voice_connector`` config block:

    /claude/mcp   /grok/mcp   /chatgpt/mcp   /gemini/mcp

each a streamable HTTP MCP endpoint with the same tools. The path names the
caller in the call log. A vendor that is switched off, and any other path,
answers 404.

Run: ``python scripts/launcher.py voice-connector`` (the tray does this while
``voice_connector.enabled`` is true).
"""

from __future__ import annotations

import datetime
import logging
import time
from contextlib import AsyncExitStack, asynccontextmanager
from typing import Iterable, Optional

import anyio
from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import ToolAnnotations
from starlette.applications import Starlette
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from src.voice_connector import tools
from src.voice_connector.access import HEADER, AccessVerifier
from src.voice_connector.call_log import NONE, CallLog
from src.voice_connector.config import VENDORS, VoiceConnectorConfig

logger = logging.getLogger(__name__)

LOOPBACK = "127.0.0.1"

INSTRUCTIONS = (
    "The owner's voice connector to their home launcher. For now it only proves "
    "the connection: ping answers with a fixed sentence, and echo_note returns "
    "the length of a note without storing it."
)


def _vendor_of(path: str) -> str:
    """The vendor a path names (``/claude/mcp`` → ``claude``), or ``""``."""
    parts = path.strip("/").split("/")
    if len(parts) == 2 and parts[1] == "mcp" and parts[0] in VENDORS:
        return parts[0]
    return ""


def _timed(call_log: CallLog, vendor: str, tool: str, text_length: int, reply):
    """Run one tool body and log it, whether it answers or raises."""
    started = time.perf_counter()
    verdict = "error"
    try:
        result = reply()
        verdict = "ok"
        return result
    finally:
        call_log.record(
            vendor=vendor,
            tool=tool,
            verdict=verdict,
            duration_ms=(time.perf_counter() - started) * 1000,
            text_length=text_length,
        )


def build_vendor_server(vendor: str, call_log: CallLog, version: str) -> MCPServer:
    """One vendor's MCP server, carrying the probe's two tools."""
    server = MCPServer(name="voice-connector", version=version, instructions=INSTRUCTIONS)

    @server.tool(
        description="Check the voice connector is reachable. Speaks a fixed sentence, the version and the server time.",
        annotations=ToolAnnotations(title="Ping", read_only_hint=True, open_world_hint=False),
    )
    def ping() -> str:
        return _timed(
            call_log, vendor, "ping", 0,
            lambda: tools.ping_reply(version, datetime.datetime.now()),
        )

    @server.tool(
        description="Hand the connector a short note. Nothing is stored; the reply is the note's length.",
        annotations=ToolAnnotations(
            title="Echo a note",
            read_only_hint=False,
            destructive_hint=False,
            idempotent_hint=True,
            open_world_hint=False,
        ),
    )
    def echo_note(text: str) -> str:
        return _timed(
            call_log, vendor, "echo_note", len(text or ""),
            lambda: tools.echo_note_reply(text),
        )

    return server


class AccessGate:
    """Refuses every request without the owner's valid Access token, then
    every path that is not a switched-on vendor's, before the MCP app sees it."""

    def __init__(
        self,
        app: ASGIApp,
        *,
        verifier: AccessVerifier,
        call_log: CallLog,
        vendors: Iterable[str],
    ) -> None:
        self._app = app
        self._verifier = verifier
        self._call_log = call_log
        self._vendors = frozenset(vendors)

    def _refusal(self, scope: Scope, vendor: str, verdict: str, started: float) -> None:
        self._call_log.record(
            vendor=vendor,
            tool=NONE,
            verdict=verdict,
            duration_ms=(time.perf_counter() - started) * 1000,
        )
        logger.info(f"ℹ️ voice connector refused {scope.get('method')} {scope.get('path')}: {verdict}")

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "lifespan":
            await self._app(scope, receive, send)
            return
        if scope["type"] != "http":
            # No WebSocket route exists; close before reading anything.
            await send({"type": "websocket.close", "code": 1008})
            return
        started = time.perf_counter()
        token: Optional[str] = None
        for name, value in scope.get("headers", []):
            if name.decode("latin-1").lower() == HEADER:
                token = value.decode("latin-1").strip()
                break
        path = scope.get("path", "")
        vendor = _vendor_of(path)
        verdict = await anyio.to_thread.run_sync(self._verifier.verify, token)
        if not verdict.ok:
            self._refusal(scope, vendor, f"refused:{verdict.reason}", started)
            response = JSONResponse({"detail": verdict.message}, status_code=verdict.status)
            await response(scope, receive, send)
            return
        if vendor not in self._vendors:
            self._refusal(scope, vendor, "not-found", started)
            await JSONResponse({"detail": "Not found."}, status_code=404)(scope, receive, send)
            return
        await self._app(scope, receive, send)


def create_app(
    cfg: VoiceConnectorConfig,
    *,
    verifier: AccessVerifier,
    call_log: CallLog,
    version: str,
) -> ASGIApp:
    """The gated ASGI app serving one MCP endpoint per switched-on vendor."""
    # DNS-rebinding protection checks the Host header against a fixed list, but
    # cloudflared forwards the public hostname, which lives only in the owner's
    # dashboard. The signed Access token is the check here: a browser tricked
    # into calling this port cannot carry one.
    security = TransportSecuritySettings(enable_dns_rebinding_protection=False)
    vendors = [v for v in VENDORS if v in cfg.vendors]
    sub_apps = [
        build_vendor_server(vendor, call_log, version).streamable_http_app(
            streamable_http_path=f"/{vendor}/mcp",
            transport_security=security,
            host=LOOPBACK,
        )
        for vendor in vendors
    ]

    @asynccontextmanager
    async def lifespan(_app):
        # Each vendor's session manager runs for the life of the process.
        async with AsyncExitStack() as stack:
            for sub in sub_apps:
                await stack.enter_async_context(sub.router.lifespan_context(sub))
            yield

    inner = Starlette(routes=[route for sub in sub_apps for route in sub.routes], lifespan=lifespan)
    return AccessGate(inner, verifier=verifier, call_log=call_log, vendors=vendors)


def run_voice_connector(cfg: VoiceConnectorConfig) -> int:
    """Serve the connector on loopback until stopped; refuse to start when it
    is off or its config is incomplete."""
    import uvicorn

    from src.build_info import build_identity

    if not cfg.enabled:
        logger.info("ℹ️ voice connector is off (voice_connector.enabled is not true); not starting")
        return 0
    problems = cfg.problems()
    if problems:
        logger.error(f"❌ voice connector not started: {'; '.join(problems)}")
        return 1
    version = build_identity()["git_sha"][:7]
    call_log = CallLog()
    app = create_app(
        cfg,
        verifier=AccessVerifier.for_config(cfg),
        call_log=call_log,
        version=version,
    )
    logger.info(
        f"🎙️ voice connector {version} on http://{LOOPBACK}:{cfg.port} for "
        f"{', '.join(sorted(cfg.vendors))} (log: {call_log.path})"
    )
    uvicorn.run(app, host=LOOPBACK, port=cfg.port, log_level="warning")
    return 0

"""Browser-hardening headers on every HTTP response the webapp sends.

The page keeps its access token in ``localStorage``, so a signed-in page
framed by another site could be tricked into one-tap actions (run a job, stop
an app). ``X-Frame-Options`` and ``frame-ancestors`` allow framing only by the
launcher's own origin, which the outbox and lightbox viewers need for their
``blob:`` frames. ``nosniff`` keeps a browser from reading a served file as a
type other than the one sent, and ``Referrer-Policy`` keeps the page's URL off
requests to other sites.

A header a route already sets wins: the outbox sends its own sandboxing
``Content-Security-Policy``, and ``X-Frame-Options`` still forbids foreign
framing there. Pure ASGI, so streamed responses pass through unbuffered.
"""

from __future__ import annotations

from starlette.datastructures import MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

SECURITY_HEADERS = (
    ("X-Frame-Options", "SAMEORIGIN"),
    ("Content-Security-Policy", "frame-ancestors 'self'"),
    ("X-Content-Type-Options", "nosniff"),
    ("Referrer-Policy", "same-origin"),
)


class SecurityHeadersMiddleware:
    """Add :data:`SECURITY_HEADERS` to each HTTP response that lacks them."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def send_with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                for name, value in SECURITY_HEADERS:
                    if name not in headers:
                        headers[name] = value
            await send(message)

        await self.app(scope, receive, send_with_headers)

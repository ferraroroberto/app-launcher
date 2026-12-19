"""Short-lived, single-use, path-scoped tickets for URLs that cannot carry a header.

A WebSocket handshake, an ``EventSource`` and a download link cannot send
``Authorization``, so the page asks ``POST /api/auth/ticket`` (header-authenticated)
for a ticket bound to the one path it is about to open, and puts that in the
URL instead of the reusable bearer. The server burns a ticket the first time
anyone presents it, so a ticket copied out of a log, the history or a
``Referer`` header is already spent.
"""

from __future__ import annotations

import secrets
import threading
import time
from dataclasses import dataclass
from typing import Callable, Dict, Optional
from urllib.parse import unquote

# Long enough for a phone on a slow link to open the socket right after asking,
# short enough that a leaked ticket is useless by the time anyone reads it.
TICKET_TTL_SECONDS = 30.0

# Unredeemed tickets are capped so a caller looping on the mint endpoint cannot
# grow the store without bound; the oldest go first.
MAX_OUTSTANDING = 1000

QUERY_PARAM = "ticket"


@dataclass(frozen=True)
class Ticket:
    """What a redeemed ticket vouches for on the path it was minted for."""

    path: str
    expires_at: float
    # The minting request also held a valid passkey terminal token, so the
    # ticket stands in for that leg as well as the bearer.
    passkey_ok: bool


def normalize_path(path: str) -> str:
    """The decoded form the server routes on, so a percent-encoded path the
    page built matches ``request.url.path``."""
    return unquote(path or "")


class TicketStore:
    """In-memory ticket store; one per app, shared by HTTP and WebSocket gates."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._lock = threading.Lock()
        self._tickets: Dict[str, Ticket] = {}

    def mint(self, path: str, *, passkey_ok: bool = False) -> str:
        """A new ticket good once, for ``path`` only, for ``TICKET_TTL_SECONDS``."""
        now = self._clock()
        ticket = secrets.token_urlsafe(32)
        with self._lock:
            self._tickets = {
                t: rec for t, rec in self._tickets.items() if rec.expires_at > now
            }
            while len(self._tickets) >= MAX_OUTSTANDING:
                self._tickets.pop(next(iter(self._tickets)))
            self._tickets[ticket] = Ticket(
                path=normalize_path(path),
                expires_at=now + TICKET_TTL_SECONDS,
                passkey_ok=passkey_ok,
            )
        return ticket

    def redeem(self, ticket: str, path: str) -> Optional[Ticket]:
        """The ticket's record when it is live and was minted for ``path``.

        Any presentation spends it, a refused one included: a ticket offered
        on the wrong path has leaked somewhere and must not be tried again.
        """
        if not ticket:
            return None
        with self._lock:
            record = self._tickets.pop(ticket, None)
        if record is None:
            return None
        if record.expires_at <= self._clock():
            return None
        if record.path != normalize_path(path):
            return None
        return record

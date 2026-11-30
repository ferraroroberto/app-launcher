"""Whether an app's Google connection works, as a settings row can show it."""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from .credentials import CredentialLoader, RequestFactory, load_credentials
from .errors import (
    MissingScopeError,
    MissingTokenError,
    TokenExpiredError,
    TokenUnreadableError,
    guarded_call,
    safe_error_detail,
)
from .gmail import masked_email_address
from .scopes import CALENDAR_EVENTS, CALENDAR_READONLY, GMAIL_READONLY
from .token_store import read_last_use, read_token, token_scopes
from .transport import ServiceBuilder, build_service, close_service

logger = logging.getLogger(__name__)

CONNECTED = "connected"
MISSING = "missing"
EXPIRED = "expired"
UNKNOWN = "unknown"

# A person is waiting on the settings page, so the probe gives up long before a job would.
PROBE_TIMEOUT_S = 10


@dataclass(frozen=True)
class ConnectionStatus:
    """One connection's state. Holds no secret: the account is masked or absent.

    ``state`` is ``connected`` only when Google answered a live call just now.
    ``missing`` is a confirmed lack of consent (no token, or one without a needed
    scope), ``expired`` a refusal by Google, and everything that could not be
    established is ``unknown``.
    """

    state: str
    account: str | None
    scopes: tuple[str, ...]
    last_success: datetime | None
    detail: str


def connection_status(
    token_path: Path,
    required_scopes: Iterable[str],
    *,
    credential_loader: CredentialLoader | None = None,
    request_factory: RequestFactory | None = None,
    service_builder: ServiceBuilder | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> ConnectionStatus:
    """Probe the connection with one read-only call. Never raises.

    The probe is not a use, so it leaves ``last_success`` alone: the row says
    when the app last reached Google for its own work.
    """
    account: str | None = None
    try:
        credentials = load_credentials(
            token_path,
            tuple(required_scopes),
            credential_loader=credential_loader,
            request_factory=request_factory,
            sleep=sleep,
        )
        account = _probe(credentials, token_scopes(read_token(token_path)), service_builder)
        state, detail = CONNECTED, "Google answered"
    except (MissingTokenError, MissingScopeError) as exc:
        state, detail = MISSING, str(exc)
    except TokenExpiredError as exc:
        state, detail = EXPIRED, str(exc)
    except Exception as exc:
        state, detail = UNKNOWN, safe_error_detail(exc)
        logger.warning("⚠️ Google connection not established: %s", detail)
    return ConnectionStatus(
        state=state,
        account=account,
        scopes=_readable_scopes(token_path),
        last_success=read_last_use(token_path),
        detail=detail,
    )


def _readable_scopes(token_path: Path) -> tuple[str, ...]:
    try:
        return token_scopes(read_token(token_path))
    except (MissingTokenError, TokenUnreadableError):
        return ()


def _probe(credentials: Any, granted: tuple[str, ...], service_builder: ServiceBuilder | None) -> str | None:
    """One read the grant allows; returns the masked account when that read names it."""
    if GMAIL_READONLY in granted:
        api, version, read = "gmail", "v1", _gmail_account
    elif CALENDAR_READONLY in granted:
        api, version, read = "calendar", "v3", _primary_calendar_account
    elif CALENDAR_EVENTS in granted:
        api, version, read = "calendar", "v3", _own_event_account
    else:
        raise TokenUnreadableError("the Google token holds no scope this package can check")
    service = build_service(
        api, version, credentials, service_builder=service_builder, request_timeout_s=PROBE_TIMEOUT_S
    )
    try:
        address = guarded_call(api.capitalize(), lambda: read(service), lambda: None)
    finally:
        close_service(service)
    return masked_email_address(address) if address else None


def _gmail_account(service: Any) -> str:
    return str(service.users().getProfile(userId="me").execute().get("emailAddress") or "")


def _primary_calendar_account(service: Any) -> str:
    # The primary calendar's id is the account's address.
    return str(service.calendars().get(calendarId="primary").execute().get("id") or "")


def _own_event_account(service: Any) -> str:
    # `calendar.events` cannot read the calendar's id. Google marks the account's
    # own address with `self` on an event it created or organizes.
    response = service.events().list(calendarId="primary", maxResults=10).execute()
    for event in response.get("items") or []:
        for role in ("creator", "organizer"):
            person = event.get(role) or {}
            if person.get("self") and person.get("email"):
                return str(person["email"])
    return ""

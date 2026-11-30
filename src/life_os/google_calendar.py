"""The Google grant Life OS skills use for the calendar, as Settings reads it.

The token belongs to the life-os checkout: its ``_shared/calendar`` helper writes
events with it, and reads which calendars it may write to from this app's
``webapp_config.json``. This module only looks: the connection's state, and the
names of the calendars that can be picked. Nothing here creates or deletes.

``calendar.events`` alone cannot list calendar names, so the consent asks for
``calendar.readonly`` beside it.
"""

from __future__ import annotations

import logging
import os
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from src.google_connection_routes import GoogleConnection
from src.google_oauth import (
    CALENDAR_EVENTS,
    CALENDAR_READONLY,
    GoogleLibrariesMissingError,
    MissingScopeError,
    MissingTokenError,
    TokenExpiredError,
    load_credentials,
    safe_error_detail,
)
from src.google_oauth.errors import guarded_call
from src.google_oauth.transport import build_service, close_service

logger = logging.getLogger(__name__)

CONNECTION_ID = "calendar"
CONNECTION_LABEL = "Google Calendar"
SCOPES = (CALENDAR_EVENTS, CALENDAR_READONLY)

#: Relative to the life-os checkout, where its calendar helper keeps it.
HELPER_DIR = Path(".claude") / "skills" / "_shared" / "calendar"
TOKEN_REL = HELPER_DIR / "state" / "google_token.json"

#: Names another token file, so a disposable instance never reads the real one.
TOKEN_ENV = "LAUNCHER_LIFE_OS_CALENDAR_TOKEN"

#: Shown on screen, so relative to the life-os folder: no user name, no machine path.
CONSENT_COMMAND = (
    r"cd .claude\skills\_shared\calendar; py -m vendor.google_oauth "
    "--token state/google_token.json --scope calendar.events --scope calendar.readonly"
)

#: Google accepts this as the account's own calendar, and it is what the helper
#: assumes. Saving it keeps the account's address out of the config and the page.
PRIMARY_ID = "primary"

# A person is waiting on the sheet.
_REQUEST_TIMEOUT_S = 10

_REASONS: tuple[tuple[type[Exception], str], ...] = (
    (MissingTokenError, "Google Calendar is not connected yet."),
    (MissingScopeError, "The Google sign-in cannot list calendars. Reconnect to grant it."),
    (TokenExpiredError, "Google no longer accepts the sign-in. Reconnect."),
    (GoogleLibrariesMissingError, "The Google libraries are not installed on this PC."),
)
_REASON_UNKNOWN = "The calendars could not be read from Google."


def token_path(life_os_dir: str, env: Mapping[str, str] = os.environ) -> Path:
    override = env.get(TOKEN_ENV, "").strip()
    return Path(override) if override else Path(life_os_dir) / TOKEN_REL


def connection(life_os_dir: str) -> GoogleConnection:
    """The one grant the Settings row shows, for the configured life-os checkout."""
    return GoogleConnection(
        id=CONNECTION_ID,
        label=CONNECTION_LABEL,
        token_path=token_path(life_os_dir),
        scopes=SCOPES,
        consent_command=CONSENT_COMMAND,
    )


def writable_calendars(
    life_os_dir: str,
    *,
    credential_loader: Callable[..., Any] | None = None,
    request_factory: Callable[[], Any] | None = None,
    service_builder: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    """``{available, reason, calendars: [{id, name, primary}]}``. Never raises.

    ``available`` is false whenever the list could not be read, with the reason,
    so an empty list always means "Google answered, nothing is writable".
    """
    try:
        credentials = load_credentials(
            token_path(life_os_dir),
            (CALENDAR_READONLY,),
            credential_loader=credential_loader,
            request_factory=request_factory,
        )
        service = build_service(
            "calendar", "v3", credentials,
            service_builder=service_builder, request_timeout_s=_REQUEST_TIMEOUT_S,
        )
        try:
            entries = guarded_call("Calendar", lambda: _writable_entries(service), lambda: None)
        finally:
            close_service(service)
    except Exception as exc:
        logger.warning("⚠️ Life OS calendars not listed: %s", safe_error_detail(exc, "Calendar"))
        reason = next((text for kind, text in _REASONS if isinstance(exc, kind)), _REASON_UNKNOWN)
        return {"available": False, "reason": reason, "calendars": []}
    calendars = [_calendar(entry) for entry in entries if entry.get("id")]
    calendars.sort(key=lambda c: (not c["primary"], c["name"].casefold()))
    return {"available": True, "reason": None, "calendars": calendars}


def _writable_entries(service: Any) -> list[dict[str, Any]]:
    entries: list[dict[str, Any]] = []
    kwargs: dict[str, Any] = {"minAccessRole": "writer"}
    while True:
        page = service.calendarList().list(**kwargs).execute()
        entries.extend(page.get("items") or [])
        if not page.get("nextPageToken"):
            return entries
        kwargs["pageToken"] = page["nextPageToken"]


def _calendar(entry: Mapping[str, Any]) -> dict[str, Any]:
    if entry.get("primary"):
        # Google names the primary calendar after the account's address.
        return {"id": PRIMARY_ID, "name": "Primary calendar", "primary": True}
    name = entry.get("summaryOverride") or entry.get("summary") or "Unnamed calendar"
    return {"id": str(entry["id"]), "name": str(name), "primary": False}

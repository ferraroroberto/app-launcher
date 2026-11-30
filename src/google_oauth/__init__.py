"""One Google OAuth client for the whole fleet: consent, credentials, Gmail and Calendar.

Vendor-verbatim package: adopters copy it unchanged into ``src/google_oauth/``
beside ``src/fleet_root.py``. Every app shares one OAuth client file kept
outside every repo (:func:`shared_client_path`) and holds its own token with the
narrowest scopes it needs. The Google libraries are imported only when a real
client is built, so importing this package, and testing with fakes, needs none
of them.

Never log or print a client secret, a token, or a Google response body: errors
carry text from :func:`safe_error_detail` only. Reference: ``docs/google-oauth.md``
in project-scaffolding.
"""

from __future__ import annotations

from .calendar import (
    MARKER_FILTER,
    BackupFailedError,
    CalendarEvent,
    MarkerGuardError,
    carries_marker,
    normalize_event,
)
from .calendar_client import CalendarClient, DeleteResult, build_calendar_client
from .consent import ConsentError, authorize
from .credentials import load_credentials
from .errors import (
    GoogleApiError,
    GoogleLibrariesMissingError,
    MissingScopeError,
    MissingTokenError,
    TokenExpiredError,
    TokenUnreadableError,
    TransientNetworkError,
    safe_error_detail,
)
from .gmail import (
    GmailLabel,
    GmailMailbox,
    GmailProfile,
    GmailReadClient,
    GmailSearch,
    GmailSender,
    GmailSource,
    NormalizedEmail,
    masked_email_address,
    normalize_message,
)
from .gmail_client import GoogleGmailClient, build_gmail_client
from .scopes import CALENDAR_EVENTS, CALENDAR_READONLY, GMAIL_READONLY
from .shared_client import SharedClientError, shared_client_path
from .status import CONNECTED, EXPIRED, MISSING, UNKNOWN, ConnectionStatus, connection_status

__all__ = [
    "CALENDAR_EVENTS",
    "CALENDAR_READONLY",
    "CONNECTED",
    "EXPIRED",
    "GMAIL_READONLY",
    "MARKER_FILTER",
    "MISSING",
    "UNKNOWN",
    "BackupFailedError",
    "CalendarClient",
    "CalendarEvent",
    "ConnectionStatus",
    "ConsentError",
    "DeleteResult",
    "GmailLabel",
    "GmailMailbox",
    "GmailProfile",
    "GmailReadClient",
    "GmailSearch",
    "GmailSender",
    "GmailSource",
    "GoogleApiError",
    "GoogleGmailClient",
    "GoogleLibrariesMissingError",
    "MarkerGuardError",
    "MissingScopeError",
    "MissingTokenError",
    "NormalizedEmail",
    "SharedClientError",
    "TokenExpiredError",
    "TokenUnreadableError",
    "TransientNetworkError",
    "authorize",
    "build_calendar_client",
    "build_gmail_client",
    "carries_marker",
    "connection_status",
    "load_credentials",
    "masked_email_address",
    "normalize_event",
    "normalize_message",
    "safe_error_detail",
    "shared_client_path",
]

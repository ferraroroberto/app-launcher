"""The Calendar client: list, get, insert, and a delete that only touches fleet events."""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .calendar import backup_path, require_marker, with_marker, write_backup
from .credentials import CredentialLoader, RequestFactory, load_credentials
from .errors import guarded_call
from .token_store import UseRecorder
from .transport import DEFAULT_REQUEST_TIMEOUT_S, ServiceBuilder, build_service, close_service

logger = logging.getLogger(__name__)

# googleapiclient retries dropped connections and 5xx/429 itself when asked. A
# read is safe to repeat; an insert or a delete is not, so neither asks.
READ_RETRIES = 3


@dataclass(frozen=True)
class DeleteResult:
    """What a delete did. On a dry run ``backup`` is where it would have been written."""

    event_id: str
    calendar_id: str
    backup: Path
    dry_run: bool


class CalendarClient:
    """Narrow Calendar surface; the Google service is never handed out.

    ``app`` is stamped on every event it creates. ``backup_root`` is where a
    delete saves the event first: the app's own git-ignored or runtime folder,
    because a backup holds real calendar content.
    """

    def __init__(
        self,
        service: Any,
        *,
        app: str,
        backup_root: Path,
        on_success: Callable[[], None] = lambda: None,
        now: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
    ) -> None:
        self._service = service
        self._app = app
        self._backup_root = backup_root
        self._on_success = on_success
        self._now = now

    def _call(self, call: Callable[[], Any]) -> Any:
        return guarded_call("Calendar", call, self._on_success)

    def list_events(
        self,
        *,
        calendar_id: str,
        time_min: datetime,
        time_max: datetime,
        private_extended_property: str | None = None,
    ) -> list[dict[str, Any]]:
        """Expanded single events in ``[time_min, time_max)``, in time order.

        ``private_extended_property`` (``"key=value"``, e.g. ``MARKER_FILTER``)
        filters on Google's side, so other people's events are never fetched.
        """
        kwargs: dict[str, Any] = {
            "calendarId": calendar_id,
            "timeMin": _rfc3339(time_min),
            "timeMax": _rfc3339(time_max),
            "singleEvents": True,
            "orderBy": "startTime",
            "maxResults": 250,
        }
        if private_extended_property:
            kwargs["privateExtendedProperty"] = private_extended_property
        events: list[dict[str, Any]] = []
        while True:
            response = self._call(lambda: self._service.events().list(**kwargs).execute(num_retries=READ_RETRIES))
            events.extend(response.get("items") or [])
            if not response.get("nextPageToken"):
                return events
            kwargs["pageToken"] = response["nextPageToken"]

    def get_event(self, *, calendar_id: str, event_id: str) -> dict[str, Any]:
        """One event resource, as Google holds it now."""
        request = {"calendarId": calendar_id, "eventId": event_id}
        event: dict[str, Any] = self._call(
            lambda: self._service.events().get(**request).execute(num_retries=READ_RETRIES)
        )
        return event

    def calendar_access_role(self, calendar_id: str) -> str | None:
        """The account's role on a calendar, read without trying a write. Needs ``calendar.readonly``."""
        entry = self._call(
            lambda: self._service.calendarList().get(calendarId=calendar_id).execute(num_retries=READ_RETRIES)
        )
        role = entry.get("accessRole")
        return str(role) if role else None

    def insert_event(self, *, calendar_id: str, event: Mapping[str, Any]) -> dict[str, Any]:
        """Create an event carrying the fleet marker; returns the created resource."""
        body = with_marker(event, app=self._app)
        created: dict[str, Any] = self._call(
            lambda: self._service.events().insert(calendarId=calendar_id, body=body).execute()
        )
        return created

    def delete_event(
        self, event: Mapping[str, Any], *, calendar_id: str, reason: str, dry_run: bool = False
    ) -> DeleteResult:
        """Back up and delete one event the fleet created; anything else is refused.

        The order is the contract. The marker is checked on the resource the
        caller holds, before any API call. The event is then read again and
        checked again, because only Google's own copy proves the marker is really
        there, and that copy is what the backup must hold. The backup is written,
        the delete is logged, and only then is it sent. A dry run stops before
        the backup.
        """
        event_id = require_marker(event)
        live = self.get_event(calendar_id=calendar_id, event_id=event_id)
        require_marker(live, event_id=event_id)
        path = backup_path(self._backup_root, calendar_id=calendar_id, event_id=event_id, now=self._now())
        result = DeleteResult(event_id=event_id, calendar_id=calendar_id, backup=path, dry_run=dry_run)
        if dry_run:
            logger.info("ℹ️ dry run: would delete calendar event %s (%s)", event_id, reason)
            return result
        write_backup(path, live)
        # Logged before the call, so a crash in between still names the event and its backup.
        logger.info("🗑️ deleting calendar event %s (%s), backup in %s", event_id, reason, path.parent)
        self._call(lambda: self._service.events().delete(calendarId=calendar_id, eventId=event_id).execute())
        return result

    def close(self) -> None:
        """Release the HTTP transport."""
        close_service(self._service)


def build_calendar_client(
    token_path: Path,
    *,
    app: str,
    scopes: Iterable[str],
    backup_root: Path,
    credential_loader: CredentialLoader | None = None,
    request_factory: RequestFactory | None = None,
    service_builder: ServiceBuilder | None = None,
    request_timeout_s: int = DEFAULT_REQUEST_TIMEOUT_S,
) -> CalendarClient:
    """A Calendar client on the app's own token, which must hold ``scopes``."""
    credentials = load_credentials(
        token_path, scopes, credential_loader=credential_loader, request_factory=request_factory
    )
    service = build_service(
        "calendar", "v3", credentials, service_builder=service_builder, request_timeout_s=request_timeout_s
    )
    return CalendarClient(service, app=app, backup_root=backup_root, on_success=UseRecorder(token_path))


def _rfc3339(moment: datetime) -> str:
    return (moment if moment.tzinfo is not None else moment.astimezone()).isoformat()

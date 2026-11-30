"""The read-only Gmail client behind ``GmailMailbox``."""

from __future__ import annotations

import time
from collections.abc import Callable
from functools import partial
from pathlib import Path
from typing import Any

from .credentials import CredentialLoader, RequestFactory, load_credentials
from .errors import guarded_call, http_status
from .scopes import GMAIL_READONLY
from .token_store import UseRecorder
from .transport import DEFAULT_REQUEST_TIMEOUT_S, ServiceBuilder, build_service, close_service

# Gmail's batch endpoint accepts up to 100 calls; Google recommends staying ≤50.
_BATCH_SIZE = 50

# Gmail's per-user rate budget is ~250 quota units/second and a message GET costs
# 5 units, so one 50-GET batch consumes a full second of budget. Firing batches
# back-to-back trips the limiter mid-window (observed live),
# hence one pause between batches and bounded backoff for items that still 429.
_BATCH_PAUSE_S = 1.0
_RETRY_ATTEMPTS = 3
_RETRYABLE_STATUSES = frozenset({429, 500, 503})


class GoogleGmailClient:
    """Narrow adapter over the official Gmail discovery client."""

    def __init__(self, service: Any, *, on_success: Callable[[], None] = lambda: None) -> None:
        self._service = service
        self._on_success = on_success

    def _call(self, call: Callable[[], Any]) -> Any:
        return guarded_call("Gmail", call, self._on_success)

    def get_profile(self) -> dict[str, Any]:
        response: dict[str, Any] = self._call(self._service.users().getProfile(userId="me").execute)
        return response

    def list_labels(self) -> list[dict[str, Any]]:
        response = self._call(self._service.users().labels().list(userId="me").execute)
        return list(response.get("labels") or [])

    def list_message_ids(
        self,
        *,
        query: str,
        label_ids: list[str] | None = None,
    ) -> list[str]:
        message_ids: list[str] = []
        page_token: str | None = None
        while True:
            kwargs: dict[str, Any] = {
                "userId": "me",
                "q": query,
                "maxResults": 500,
                "includeSpamTrash": False,
            }
            if label_ids:
                kwargs["labelIds"] = label_ids
            if page_token:
                kwargs["pageToken"] = page_token
            response = self._call(self._service.users().messages().list(**kwargs).execute)
            message_ids.extend(
                str(message["id"])
                for message in response.get("messages") or []
                if message.get("id")
            )
            page_token = response.get("nextPageToken")
            if not page_token:
                return message_ids

    def get_message(
        self,
        message_id: str,
        *,
        metadata_only: bool = False,
    ) -> dict[str, Any]:
        response: dict[str, Any] = self._call(self._get_request(message_id, metadata_only).execute)
        return response

    def get_messages(
        self,
        message_ids: list[str],
        *,
        metadata_only: bool = False,
    ) -> list[dict[str, Any]]:
        """Fetch many messages via the API batch endpoint (≤50 per round-trip).

        Sequential per-message GETs are latency-dominated — a 30-day window costs
        hundreds of round-trips; batching collapses that to a handful.
        Batches are paced against the per-user rate budget and rate-limited items
        retry with exponential backoff; results come back in ``message_ids``
        order, and the first non-retryable (or retry-exhausted) failure aborts
        the whole read so callers never advance on a partial window.
        """
        collected: dict[str, dict[str, Any]] = {}
        for start in range(0, len(message_ids), _BATCH_SIZE):
            if start:
                time.sleep(_BATCH_PAUSE_S)
            chunk = message_ids[start : start + _BATCH_SIZE]
            self._call(partial(self._execute_batch, chunk, metadata_only, collected))
        return [collected[mid] for mid in message_ids if mid in collected]

    def _execute_batch(
        self,
        chunk: list[str],
        metadata_only: bool,
        collected: dict[str, dict[str, Any]],
    ) -> None:
        remaining = list(chunk)
        for attempt in range(_RETRY_ATTEMPTS + 1):
            failures = self._attempt_batch(remaining, metadata_only, collected)
            if not failures:
                return
            fatal = [exc for _, exc in failures if not _is_retryable(exc)]
            if fatal or attempt == _RETRY_ATTEMPTS:
                raise (fatal or [failures[0][1]])[0]
            remaining = [message_id for message_id, _ in failures]
            time.sleep(2**attempt)

    def _attempt_batch(
        self,
        message_ids: list[str],
        metadata_only: bool,
        collected: dict[str, dict[str, Any]],
    ) -> list[tuple[str, Exception]]:
        failures: list[tuple[str, Exception]] = []

        def _collect(request_id: str, response: Any, exception: Exception | None) -> None:
            if exception is not None:
                failures.append((request_id, exception))
            elif response is not None:
                collected[request_id] = response

        batch = self._service.new_batch_http_request(callback=_collect)
        for message_id in message_ids:
            batch.add(
                self._get_request(message_id, metadata_only),
                request_id=message_id,
            )
        batch.execute()
        return failures

    def _get_request(self, message_id: str, metadata_only: bool) -> Any:
        kwargs: dict[str, Any] = {
            "userId": "me",
            "id": message_id,
            "format": "metadata" if metadata_only else "full",
        }
        if metadata_only:
            kwargs["metadataHeaders"] = [
                "Message-ID",
                "In-Reply-To",
                "References",
                "From",
                "To",
                "Subject",
                "Date",
            ]
        return self._service.users().messages().get(**kwargs)

    def close(self) -> None:
        close_service(self._service)


def build_gmail_client(
    token_path: Path,
    *,
    credential_loader: CredentialLoader | None = None,
    request_factory: RequestFactory | None = None,
    service_builder: ServiceBuilder | None = None,
    request_timeout_s: int = DEFAULT_REQUEST_TIMEOUT_S,
) -> GoogleGmailClient:
    """Load/refresh an OAuth token and build the read-only client."""
    credentials = load_credentials(
        token_path, (GMAIL_READONLY,), credential_loader=credential_loader, request_factory=request_factory
    )
    service = build_service(
        "gmail",
        "v1",
        credentials,
        service_builder=service_builder,
        request_timeout_s=request_timeout_s,
    )
    return GoogleGmailClient(service, on_success=UseRecorder(token_path))


def _is_retryable(exc: Exception) -> bool:
    return http_status(exc) in _RETRYABLE_STATUSES or isinstance(exc, TimeoutError)

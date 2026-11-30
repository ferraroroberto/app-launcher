"""Load an app's token, refresh it when it has run out, and save what came back."""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any

from .errors import (
    EXPIRED_TEXT,
    MissingScopeError,
    TokenExpiredError,
    TokenUnreadableError,
    TransientNetworkError,
    google_module,
    safe_error,
)
from .scopes import missing_scopes
from .token_store import read_token, token_scopes, write_atomically

logger = logging.getLogger(__name__)

# A scheduled job calls the token endpoint every few minutes, so a dropped
# connection is a matter of when. Three attempts with a 2 s then 4 s pause ride
# out a blip without stalling the job.
REFRESH_ATTEMPTS = 3
REFRESH_BACKOFF_S = 2.0

CredentialLoader = Callable[[dict[str, Any], list[str]], Any]
RequestFactory = Callable[[], Any]


def load_credentials(
    token_path: Path,
    required_scopes: Iterable[str],
    *,
    credential_loader: CredentialLoader | None = None,
    request_factory: RequestFactory | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> Any:
    """The app's credentials, refreshed if they had run out.

    The token is loaded with the scopes it was granted, never with the caller's:
    asking a refresh for a scope outside the grant makes Google refuse a good
    token. A grant that lacks a required scope raises before any network call.

    A connection failure is retried, then raised as
    :class:`TransientNetworkError`. A refused grant is :class:`TokenExpiredError`
    and is never retried. Any other refusal is a ``GoogleApiError``: it is not
    proof that the grant is dead.
    """
    data = read_token(token_path)
    granted = token_scopes(data)
    absent = missing_scopes(granted, required_scopes)
    if absent:
        raise MissingScopeError(f"the Google token was not granted {', '.join(absent)}; run the app's consent again")
    if credential_loader is None:
        credential_loader = google_module("google.oauth2.credentials").Credentials.from_authorized_user_info
    if request_factory is None:
        request_factory = google_module("google.auth.transport.requests").Request
    try:
        credentials = credential_loader(data, list(granted))
    except (AttributeError, TypeError, ValueError):
        raise TokenUnreadableError("the Google token file has a missing or malformed field") from None
    if not credentials.valid and credentials.refresh_token:
        _refresh(credentials, request_factory, sleep)
        write_atomically(token_path, credentials.to_json())
    if not credentials.valid:
        raise TokenExpiredError(EXPIRED_TEXT)
    return credentials


def _refresh(credentials: Any, request_factory: RequestFactory, sleep: Callable[[float], None]) -> None:
    for attempt in range(1, REFRESH_ATTEMPTS + 1):
        try:
            credentials.refresh(request_factory())
            return
        except Exception as exc:
            # By class name, so a fake can stand in with google-auth not installed.
            if type(exc).__name__ != "TransportError":
                raise safe_error(exc, "Google token") from None
        if attempt < REFRESH_ATTEMPTS:
            delay = REFRESH_BACKOFF_S * attempt
            logger.warning(
                "⚠️ Google token refresh could not reach Google (attempt %d/%d), retrying in %.0fs",
                attempt, REFRESH_ATTEMPTS, delay,
            )
            sleep(delay)
    raise TransientNetworkError(
        f"Google token refresh could not reach Google after {REFRESH_ATTEMPTS} attempts (not an auth failure)"
    )

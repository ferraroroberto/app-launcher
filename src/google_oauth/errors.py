"""Error types, and the only error text this package lets out.

A Google error can quote the request it answers, and a token error can quote the
token endpoint's reply, so no message here echoes one: only a status class, an
exception type or our own words.
"""

from __future__ import annotations

from collections.abc import Callable
from importlib import import_module
from typing import Any

EXPIRED_TEXT = "Google no longer accepts this token; run the app's consent again"


class GoogleLibrariesMissingError(RuntimeError):
    """The Google client libraries are not installed in this interpreter."""


class MissingTokenError(RuntimeError):
    """The app has no token yet: its consent has not been run."""


class TokenUnreadableError(RuntimeError):
    """A token file is there but cannot be read as a token."""


class MissingScopeError(RuntimeError):
    """The token exists but was not granted a scope the caller needs."""


class TokenExpiredError(RuntimeError):
    """Google no longer accepts the grant: expired or revoked. Consent again."""


class TransientNetworkError(RuntimeError):
    """Google's token endpoint could not be reached; the token may be perfectly good."""


class GoogleApiError(RuntimeError):
    """A failed call, with text safe for a log or a status row.

    ``status`` is the HTTP status, or ``None`` when no response arrived.
    """

    def __init__(self, detail: str, *, status: int | None = None) -> None:
        super().__init__(detail)
        self.status = status


#: Errors whose message this package wrote itself, so it is safe to show.
OWN_ERRORS = (
    GoogleApiError,
    GoogleLibrariesMissingError,
    MissingScopeError,
    MissingTokenError,
    TokenExpiredError,
    TokenUnreadableError,
    TransientNetworkError,
)


def google_module(name: str) -> Any:
    """Import one Google library module, or say plainly that it is not installed."""
    try:
        return import_module(name)
    except ImportError as exc:
        raise GoogleLibrariesMissingError(
            f"Google library {name} is not installed; see docs/google-oauth.md for the requirements"
        ) from exc


def http_status(exc: BaseException) -> int | None:
    """The HTTP status a Google API exception carries, if it carries one."""
    status = getattr(getattr(exc, "resp", None), "status", None)
    try:
        return int(status) if status is not None else None
    except (TypeError, ValueError):
        return None


def is_invalid_grant(exc: BaseException) -> bool:
    """True for google-auth's refusal of a refresh token (``invalid_grant``), nothing else.

    By class name, so a fake can stand in with google-auth not installed.
    """
    if type(exc).__name__ != "RefreshError":
        return False
    return any(
        (isinstance(arg, dict) and arg.get("error") == "invalid_grant")
        or (isinstance(arg, str) and arg.startswith("invalid_grant"))
        for arg in exc.args
    )


def safe_error_detail(exc: BaseException, api_name: str = "Google") -> str:
    """Describe a failure without echoing mail, calendar or token content."""
    if isinstance(exc, OWN_ERRORS):
        return str(exc)
    if isinstance(exc, TimeoutError):
        return f"{api_name} API request timed out: network stalled or Google unreachable"
    status = http_status(exc)
    if status == 401:
        return EXPIRED_TEXT
    if status == 403:
        return f"{api_name} API permission or quota denied"
    if status == 404:
        return f"{api_name} API found no such item"
    if status == 429:
        return f"{api_name} API quota exceeded"
    return f"{api_name} API request failed ({type(exc).__name__})"


def safe_error(exc: BaseException, api_name: str) -> RuntimeError:
    """The error to raise in place of ``exc``: ours as it is, Google's as safe text.

    Raise it ``from None``: a traceback prints the original's message, which can
    quote content. A refused token refresh can surface inside any API call, so it
    is named as an expired grant here too.
    """
    if isinstance(exc, OWN_ERRORS):
        return exc
    if is_invalid_grant(exc) or http_status(exc) == 401:
        return TokenExpiredError(EXPIRED_TEXT)
    return GoogleApiError(safe_error_detail(exc, api_name), status=http_status(exc))


def guarded_call(api_name: str, call: Callable[[], Any], on_success: Callable[[], None]) -> Any:
    """Run one API call, with any failure raised through :func:`safe_error`."""
    try:
        result = call()
    except Exception as exc:
        raise safe_error(exc, api_name) from None
    on_success()
    return result

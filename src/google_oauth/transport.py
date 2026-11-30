"""The HTTP transport behind every client, with a timeout on each request.

Google's discovery client otherwise runs on httplib2's default, which is no
timeout at all: a dropped connection blocks a scheduled job forever.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from .errors import google_module

DEFAULT_REQUEST_TIMEOUT_S = 60

ServiceBuilder = Callable[[str, str, Any], Any]


def build_service(
    api: str,
    version: str,
    credentials: Any,
    *,
    service_builder: ServiceBuilder | None = None,
    request_timeout_s: int = DEFAULT_REQUEST_TIMEOUT_S,
) -> Any:
    """One Google API service over a bounded transport; a test passes its own builder.

    Not thread-safe, as httplib2 is not: build one service per thread.
    """
    if service_builder is not None:
        return service_builder(api, version, credentials)
    http = google_module("google_auth_httplib2").AuthorizedHttp(
        credentials, http=google_module("httplib2").Http(timeout=request_timeout_s)
    )
    return google_module("googleapiclient.discovery").build(api, version, http=http, cache_discovery=False)


def close_service(service: Any) -> None:
    """Close the transport behind a service, if it has one."""
    close = getattr(getattr(service, "_http", None), "close", None)
    if callable(close):
        close()

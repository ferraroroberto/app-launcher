"""The usage log's tap events as the page sends them, for outcome counters."""

from __future__ import annotations

import json
import re
from typing import Callable

from playwright.sync_api import Page, Route

from tests.e2e.fixtures.waits import flush_requests


def capture_taps(page: Page) -> Callable[[str], list[str]]:
    """Answer the usage endpoint here. The returned call flushes the page's queue
    and lists every tap id sent so far that starts with ``prefix``."""
    taps: list[str] = []

    def record(route: Route) -> None:
        events = json.loads(route.request.post_data or "{}").get("events", [])
        taps.extend(e["id"] for e in events if e["kind"] == "tap")
        route.fulfill(json={"accepted": len(events), "rejected": 0})

    page.route(re.compile(r".*/api/usage/events$"), record)

    def sent(prefix: str) -> list[str]:
        page.evaluate("() => window.dispatchEvent(new Event('pagehide'))")
        flush_requests(page)
        return [tap for tap in taps if tap.startswith(prefix)]

    return sent

"""The Google scopes a fleet app may ask for, and what a grant lacks."""

from __future__ import annotations

from collections.abc import Iterable

GMAIL_READONLY = "https://www.googleapis.com/auth/gmail.readonly"
CALENDAR_READONLY = "https://www.googleapis.com/auth/calendar.readonly"
CALENDAR_EVENTS = "https://www.googleapis.com/auth/calendar.events"

#: The short names the consent command takes. Nothing broader is offered: no
#: sending, no mailbox changes, no calendar management.
SCOPE_NAMES = {
    "gmail.readonly": GMAIL_READONLY,
    "calendar.readonly": CALENDAR_READONLY,
    "calendar.events": CALENDAR_EVENTS,
}


def missing_scopes(granted: Iterable[str], required: Iterable[str]) -> tuple[str, ...]:
    """The required scopes the grant does not carry, in the order they were required."""
    held = set(granted)
    return tuple(scope for scope in required if scope not in held)

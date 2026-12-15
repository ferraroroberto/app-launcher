"""The replies of the probe's two tools. Neither touches the launcher.

The wording is meant to be spoken: a vendor's voice mode reads the reply out,
so it is a short sentence rather than a data structure.
"""

from __future__ import annotations

import datetime

#: The sentence ``ping`` always starts with, so a listener can tell the
#: connector answered rather than the assistant making something up.
PING_SENTENCE = "The voice connector is reachable."


def ping_reply(version: str, now: datetime.datetime) -> str:
    """The fixed sentence, the connector version and the server time."""
    return f"{PING_SENTENCE} Version {version}. Server time {now:%H:%M}."


def echo_note_reply(text: str) -> str:
    """The note's length; the note itself is neither stored nor repeated."""
    count = len(text or "")
    unit = "character" if count == 1 else "characters"
    return f"Received a note of {count} {unit}. Nothing was stored."

"""The replies of the tools that touch nothing in the launcher: the probe's
``ping`` and ``echo_note``, and ``status``. The read tools are in
:mod:`.sessions`, :mod:`.reading` and :mod:`.life_os`.

The wording is meant to be spoken: a vendor's voice mode reads the reply out,
so it is a short sentence rather than a data structure.
"""

from __future__ import annotations

import datetime

from src.voice_connector.guard.armed import left_words

#: The sentence ``ping`` always starts with, so a listener can tell the
#: connector answered rather than the assistant making something up.
PING_SENTENCE = "The voice connector is reachable."


def ping_reply(version: str, now: datetime.datetime) -> str:
    """The fixed sentence, the connector version and the server time."""
    return f"{PING_SENTENCE} Version {version}. Server time {now:%H:%M}."


def status_reply(vendor: str, version: str, seconds_left: int) -> dict:
    """Who is calling, whether writes are armed and for how long, and the
    connector's version."""
    if seconds_left > 0:
        writes = f"armed for {left_words(seconds_left)}"
        message = f"Connected as {vendor}. Writes are armed for {left_words(seconds_left)} more."
    else:
        writes = "not armed"
        message = (f"Connected as {vendor}. Writes are not armed, so the connector can only read; "
                   "the owner arms it from the launcher's Settings.")
    return {"vendor": vendor, "writes": writes, "seconds_left": seconds_left, "version": version, "message": message}


def echo_note_reply(text: str) -> str:
    """The note's length; the note itself is neither stored nor repeated."""
    count = len(text or "")
    unit = "character" if count == 1 else "characters"
    return f"Received a note of {count} {unit}. Nothing was stored."

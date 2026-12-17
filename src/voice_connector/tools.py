"""The replies of the tools that touch nothing in the launcher: the probe's
``ping`` and ``echo_note``, and ``status``. The read tools are in
:mod:`.sessions`, :mod:`.reading` and :mod:`.life_os`.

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


def status_reply(vendor: str, version: str) -> dict:
    """Who is calling, whether writes are armed, and the connector's version.

    Nothing can write yet, so writes always read "not armed"."""
    return {
        "vendor": vendor,
        "writes": "not armed",
        "version": version,
        "message": f"Connected as {vendor}. The connector can only read; writes are not armed.",
    }


def echo_note_reply(text: str) -> str:
    """The note's length; the note itself is neither stored nor repeated."""
    count = len(text or "")
    unit = "character" if count == 1 else "characters"
    return f"Received a note of {count} {unit}. Nothing was stored."

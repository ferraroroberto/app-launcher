"""What every read tool shares: the spoken errors, one guarded launcher read,
and short plain wording for times and long text.

An answer is spoken by a vendor's voice model, so it is a small dict of plain
values and a ``message`` sentence where a list is empty; never a table, never
an id longer than the 8-character short id.
"""

from __future__ import annotations

from typing import Any, Dict, Mapping, Optional

from src.voice_connector.launcher import Fetch, LauncherError, LauncherUnreachable

#: The webapp did not answer at all. Never an empty list.
LAUNCHER_DOWN = "The launcher is not reachable right now, so nothing can be read."
#: The webapp answered but could not reach the session-host behind it.
SESSIONS_UNREADABLE = "The sessions cannot be read right now: the launcher cannot reach its session host."
#: The session was in the list a moment ago and is gone now.
SESSION_ENDED = "That session has ended."

#: Length of the session handle spoken and accepted back, as fleet-config's
#: chief_ops addresses sessions.
SHORT_ID = 8


class VoiceToolError(Exception):
    """A tool's refusal, spoken to the owner as it is."""


def read(fetch: Fetch, path: str, params: Optional[Mapping[str, Any]] = None) -> Dict[str, Any]:
    """One launcher read, its failures turned into spoken errors."""
    try:
        return fetch(path, params)
    except LauncherUnreachable as exc:
        raise VoiceToolError(LAUNCHER_DOWN) from exc
    except ValueError as exc:
        # A name that cannot be part of a launcher path (launcher.READ_ROUTES).
        raise VoiceToolError("That name cannot be looked up.") from exc
    except LauncherError as exc:
        if exc.status == 404:
            raise VoiceToolError("The launcher does not know that item.") from exc
        raise VoiceToolError(f"The launcher refused the read ({exc.status}).") from exc


def short_id(session_id: Any) -> str:
    return str(session_id or "")[:SHORT_ID]


def age_words(seconds: Any) -> str:
    """``"4 minutes"``, ``"2 hours"``; ``""`` when unknown."""
    if isinstance(seconds, bool) or not isinstance(seconds, (int, float)) or seconds < 0:
        return ""
    minutes = int(seconds // 60)
    if minutes < 1:
        return "under a minute"
    if minutes < 60:
        return f"{minutes} minute{'s' if minutes != 1 else ''}"
    hours = minutes // 60
    if hours < 48:
        return f"{hours} hour{'s' if hours != 1 else ''}"
    days = hours // 24
    return f"{days} days"


def clip(text: Any, limit: int) -> str:
    """``text`` on one line, cut at a word under ``limit`` characters."""
    flat = " ".join(str(text or "").split())
    if len(flat) <= limit:
        return flat
    cut = flat[:limit].rsplit(" ", 1)[0] or flat[:limit]
    return cut.rstrip(" ,;:.") + "…"

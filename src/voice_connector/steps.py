"""The status steps a session shows while it works, for the connector's
optional ``show_steps`` setting.

A step is the transcript route's ``activity.last``: the line the Chat strip
shows under a working session ("Running Bash", or a tool call's own
description such as "Locate the resume route"). A wait reads it once a poll
and keeps each new step once, in the order seen, so a long turn can be spoken
as progress instead of silence. No route or status source of its own: the
reads are the transcript route's forward tail, which carries ``activity``.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional

from src.voice_connector.answers import VoiceToolError, read
from src.voice_connector.launcher import Fetch
from src.voice_connector.sessions import SESSIONS

logger = logging.getLogger(__name__)

#: Labels every turn passes through; they name no step worth speaking.
PLAIN = frozenset({"Thinking", "Writing a reply"})
#: The newest steps an answer carries: enough to say what it is doing, not a
#: recitation of a long turn.
KEPT = 8


def _seconds_since(iso: Any, now: datetime) -> Optional[int]:
    try:
        start = datetime.fromisoformat(str(iso).replace("Z", "+00:00"))
    except ValueError:
        return None
    if start.tzinfo is None:
        start = start.replace(tzinfo=timezone.utc)
    seconds = int((now - start).total_seconds())
    return seconds if seconds >= 0 else None


class StepLog:
    """The steps one wait has seen, each once, oldest first."""

    def __init__(self, session_id: str, offset: Optional[int] = None) -> None:
        self.session_id = session_id
        # Where the next read starts; ``None`` reads the newest page once.
        self._offset = offset
        self.steps: List[str] = []
        self.since: Optional[str] = None
        self.working = False

    def poll(self, fetch: Fetch) -> None:
        """Read the session's activity once. A failed read records nothing:
        the steps are extra and never stop a wait or a reply."""
        params: Dict[str, Any] = {"after": self._offset} if self._offset is not None else {"limit": 1}
        try:
            body = read(fetch, f"{SESSIONS}/{self.session_id}/transcript", params)
        except VoiceToolError as exc:
            logger.info(f"ℹ️ voice connector: steps of {self.session_id[:8]} not read: {exc}")
            return
        if not body.get("available"):
            return
        size = body.get("size")
        if isinstance(size, int) and not isinstance(size, bool):
            # Read forward from here next time, so each poll carries only what is new.
            self._offset = size
        self.note(body.get("activity"))

    def note(self, activity: Any) -> None:
        """Keep ``activity``'s step when the session is working on it."""
        if not isinstance(activity, dict):
            return
        self.working = activity.get("working") is True
        if not self.working:
            return
        self.since = activity.get("since") or self.since
        step = " ".join(str(activity.get("last") or "").split())
        if step and step not in PLAIN and step not in self.steps:
            self.steps.append(step)

    def recent(self) -> List[str]:
        return self.steps[-KEPT:]

    def progress(self, waited_s: float, now: Callable[[], datetime] = lambda: datetime.now(timezone.utc)) -> str:
        """The spoken progress of a turn still running: how long it has run
        (the turn's own start when known, else how long the wait lasted) and
        its latest steps."""
        seconds = _seconds_since(self.since, now()) if self.since else None
        head = f"Still working, {seconds if seconds is not None else int(waited_s)} s in."
        recent = self.recent()
        if not recent:
            return head + " No steps reported yet."
        return f"{head} Latest steps: {'; '.join(recent)}."

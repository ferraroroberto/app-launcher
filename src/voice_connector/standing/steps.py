"""The steps a session takes while it works, for the connector's optional
``show_steps`` setting.

A step is one of the turn's own tool calls: a ``tool_call`` entry of the
transcript route's forward tail, named by the call's description ("Locate the
resume route") or, when it carries none, by what it did ("Ran Bash"). Every
call since the wait's cursor is kept, so a call that starts and ends between
two polls is still heard; sampling the route's ``activity.last`` once a poll
missed most of a busy turn. ``activity`` still says whether the session is
working and since when. No route or status source of its own.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

from src.voice_connector.answers import VoiceToolError, read
from src.voice_connector.launcher import Fetch
from src.voice_connector.tooling.sessions import SESSIONS

logger = logging.getLogger(__name__)

#: The newest steps an answer names one by one. Older ones in the same answer are counted, so a burst of calls is
#: still accounted for without a recitation.
KEPT = 12
# A call with no description is named by its flavour-normalised verb.
_VERBS = {"ran": "Ran {name}", "edited": "Edited a file", "wrote": "Wrote a file", "read": "Read a file"}


def _seconds_since(iso: Any, now: datetime) -> Optional[int]:
    try:
        start = datetime.fromisoformat(str(iso).replace("Z", "+00:00"))
    except ValueError:
        return None
    if start.tzinfo is None:
        start = start.replace(tzinfo=timezone.utc)
    seconds = int((now - start).total_seconds())
    return seconds if seconds >= 0 else None


def step_of(entry: Dict[str, Any]) -> str:
    """The spoken name of one ``tool_call`` entry."""
    label = " ".join(str(entry.get("label") or "").split())
    if label and label != entry.get("summary"):
        return label
    name = str(entry.get("name") or "tool")
    action = entry.get("action")
    verb = action.get("verb") if isinstance(action, dict) else None
    return _VERBS.get(str(verb), name).format(name=name)


def grouped(steps: List[str]) -> List[str]:
    """``steps`` with a run of the same step said once, with its count."""
    out: List[Tuple[str, int]] = []
    for step in steps:
        if out and out[-1][0] == step:
            out[-1] = (step, out[-1][1] + 1)
        else:
            out.append((step, 1))
    return [step if count == 1 else f"{step} ({count} times)" for step, count in out]


class StepLog:
    """Every step since a wait's cursor, each call once, oldest first."""

    def __init__(self, session_id: str, offset: Optional[int] = None) -> None:
        self.session_id = session_id
        # Where the next read starts; ``None`` only finds where "now" is.
        self._offset = offset
        self.steps: List[str] = []
        self._seen: Set[Tuple[Any, int]] = set()
        self.since: Optional[str] = None
        self.working = False
        # Whether the session wrote text of its own since the cursor.
        self.wrote = False

    def poll(self, fetch: Fetch) -> None:
        """Read what the session wrote since the last poll. A failed read
        records nothing: the steps are extra and never stop a wait or a reply."""
        first_look = self._offset is None
        params: Dict[str, Any] = {"limit": 1} if first_look else {"after": self._offset}
        try:
            body = read(fetch, f"{SESSIONS}/{self.session_id}/transcript", params)
        except VoiceToolError as exc:
            logger.info(f"ℹ️ voice connector: steps of {self.session_id[:8]} not read: {exc}")
            return
        if not body.get("available"):
            return
        if not first_look and not body.get("reset"):
            self.take(list(body.get("entries") or []) + list(body.get("pending") or []))
        # The route's ``tail`` is where its provisional region begins, so a call
        # still being written is read again next time instead of skipped.
        nxt = body.get("tail") if not first_look and not body.get("reset") else body.get("size")
        if isinstance(nxt, int) and not isinstance(nxt, bool):
            self._offset = nxt
        self.note(body.get("activity"))

    def take(self, entries: List[Any]) -> None:
        """Keep each top-level tool call of ``entries`` not kept before."""
        ordinal: Dict[Any, int] = {}
        for entry in entries:
            if not isinstance(entry, dict) or entry.get("sidechain"):
                continue
            if entry.get("kind") == "assistant" and str(entry.get("text") or "").strip():
                self.wrote = True
            if entry.get("kind") != "tool_call":
                continue
            offset = entry.get("offset")
            # One transcript line can hold several calls, all at its offset.
            n = ordinal[offset] = ordinal.get(offset, -1) + 1
            if (offset, n) in self._seen:
                continue
            self._seen.add((offset, n))
            self.steps.append(step_of(entry))

    def note(self, activity: Any) -> None:
        """Whether the session is working, and since when."""
        if not isinstance(activity, dict):
            return
        self.working = activity.get("working") is True
        if self.working:
            self.since = activity.get("since") or self.since

    def recent(self) -> List[str]:
        """The steps as an answer says them: runs folded, the newest
        :data:`KEPT` named and any older ones counted ahead of them."""
        steps = grouped(self.steps)
        if len(steps) <= KEPT:
            return steps
        earlier = len(steps) - KEPT
        return [f"{earlier} earlier step{'s' if earlier != 1 else ''}"] + steps[-KEPT:]

    def progress(self, waited_s: float, now: Callable[[], datetime] = lambda: datetime.now(timezone.utc)) -> str:
        """The spoken progress of a turn still running: how long it has run
        (the turn's own start when known, else how long the wait lasted) and
        its steps since the last answer."""
        seconds = _seconds_since(self.since, now()) if self.since else None
        head = f"Still working, {seconds if seconds is not None else int(waited_s)} s in."
        recent = self.recent()
        if not recent:
            return head + " No new steps since the last update."
        return f"{head} Steps since the last update: {'; '.join(recent)}."

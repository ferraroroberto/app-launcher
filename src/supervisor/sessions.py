"""A coding session that died without a clean end, as a supervised part.

The session host drops a dead session from its list within about 30 s, and the
supervisor ticks every 60 s, so a death is never read off one list. This module
remembers each hosted Claude session it saw alive, with what a resume needs
(its conversation id, folder, name and title), and judges each one that has
left the list:

* ``ok``: it ended on purpose or is back. The agent's end hook left its
  tombstone for the conversation, the chief inbox holds a ``session-end`` or
  ``stopped`` mark for it, this launcher asked the host to stop it
  (:mod:`src.supervisor.owner_stops`), or the conversation runs again in a
  live session.
* ``unknown``: the session list, the state file, the tombstone file or the
  inbox could not be read. Never ``ok``.
* ``down``: none of that. The process is gone and its hook never fired.

The hook state row's ``ended`` stamp is not the test: the launcher's own
reconcile pass stamps every row whose process is gone, crashed or not, while a
clean end deletes the row and leaves a tombstone.

Only a session :func:`src.board.cards.lane_steer.session_restart_refusal` accepts is
remembered, so a flagged session is one the Restart route can resume. The
memory is in process: a webapp restart forgets what it had seen alive.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Set

from src._json_io import read_json_or
from src.board.cards import lane_steer
from src.board.live.sessions import state_sid_for_session
from src.chief_session_end import SESSION_END_STAMP, STOPPED_STAMP
from src.supervisor import DOWN, OK, UNKNOWN, Probe, owner_stops

logger = logging.getLogger(__name__)

PART_PREFIX = "session:"
# The hook's own tombstone file, beside the state file, and how long it keeps
# a tombstone: a death older than this has no evidence left to read.
TOMBSTONE_FILENAME = "sessions-ended.json"
FORGET_AFTER_SECONDS = owner_stops.KEEP_SECONDS


def part_id(session_id: str) -> str:
    return PART_PREFIX + session_id


@dataclass(frozen=True)
class Seen:
    """What the Restart route needs to resume one remembered session."""
    session_id: str
    conversation: str
    name: str
    title: str
    project_dir: str


class SessionWatch:
    """The hosted Claude sessions seen alive, and the ones that have left."""

    def __init__(self) -> None:
        self.alive: Dict[str, Seen] = {}
        self.gone: Dict[str, Seen] = {}
        self.gone_at: Dict[str, float] = {}
        self.live_conversations: Set[str] = set()

    def observe(
        self, live: List[Dict[str, Any]], state_rows: Dict[str, Any], now: float,
    ) -> None:
        """Fold one readable session list in: new sessions are remembered, the
        ones missing or not alive move to ``gone``, expired ones are dropped."""
        running = [s for s in live if s.get("alive")]
        running_ids = {str(s.get("session_id")) for s in running}
        self.live_conversations = {
            conv for conv in (
                state_sid_for_session(live, state_rows, str(s.get("session_id"))) for s in running
            ) if conv
        }
        for sid in [k for k in self.alive if k not in running_ids]:
            self.gone[sid] = self.alive.pop(sid)
            self.gone_at[sid] = now
        for sess in running:
            sid = str(sess.get("session_id"))
            conversation = state_sid_for_session(live, state_rows, sid) or ""
            card = {**sess, "alive": True, "state_sid": conversation}
            if lane_steer.session_restart_refusal(card) is not None:
                self.alive.pop(sid, None)
                continue
            self.alive[sid] = Seen(
                session_id=sid,
                conversation=conversation,
                name=str(sess.get("name") or Path(str(sess.get("project_dir") or "")).name),
                title=str(sess.get("manual_title") or ""),
                project_dir=str(sess.get("project_dir") or ""),
            )
        for sid in [k for k, at in self.gone_at.items() if now - at > FORGET_AFTER_SECONDS]:
            self.forget(sid)

    def forget(self, session_id: str) -> None:
        self.gone.pop(session_id, None)
        self.gone_at.pop(session_id, None)

    def gone_session(self, session_id: str) -> Optional[Seen]:
        return self.gone.get(session_id)


def _tombstoned(state_file: Path, conversation: str) -> Optional[bool]:
    """Whether the end hook tombstoned ``conversation``; ``None`` when unreadable."""
    path = state_file.with_name(TOMBSTONE_FILENAME)
    if not path.exists():
        return False
    data = read_json_or(path, None, "session end tombstones", expect=dict)
    return None if data is None else conversation in data


def _marked(inbox: Path, session_id: str) -> Optional[bool]:
    """Whether the chief inbox holds an end or stop mark for the session id."""
    found = False
    for template in (SESSION_END_STAMP, STOPPED_STAMP):
        try:
            found = found or (inbox / template.format(sid=session_id)).is_file()
        except OSError:
            return None
    return found


def probe_gone(
    seen: Seen, *, state_file: str, inbox: Optional[Path],
    watch: SessionWatch, list_readable: bool,
) -> Probe:
    """One remembered, departed session's state. Blocking (reads two files)."""
    if owner_stops.was_stopped(seen.session_id):
        return Probe(OK, "stopped from the launcher")
    if not list_readable:
        return Probe(UNKNOWN, "the session list could not be read")
    if seen.conversation in watch.live_conversations:
        return Probe(OK, "its conversation runs again in a live session")
    tombstoned = _tombstoned(Path(state_file), seen.conversation)
    marked = _marked(inbox, seen.session_id) if inbox is not None else False
    if tombstoned or marked:
        return Probe(OK, "ended cleanly")
    if tombstoned is None or marked is None:
        return Probe(UNKNOWN, "whether it ended cleanly could not be read")
    return Probe(DOWN, "the session ended and its end-of-session hook never fired")

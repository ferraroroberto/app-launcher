"""A fake launcher webapp for the voice connector's tests: the GET routes the
read tools call and the POST routes the write tools call, answered from plain
dicts, with every request recorded.

``FakeLauncher.get`` and ``.post`` stand in for ``LauncherClient.get`` and
``.post``. ``down = True`` makes every call fail as an unreachable webapp
does. ``answers`` maps a route's last path segment (``input``, ``launch``) or
a whole path to the ``(status, body)`` it answers, or an exception it raises;
anything unset answers ``(200, {})``.
"""

from __future__ import annotations

import re
from typing import Any, Callable, Dict, List, Mapping, Optional, Tuple, Union

from src.voice_connector.launcher import (
    LauncherError,
    LauncherUnreachable,
    is_read_route,
    is_write_route,
)

_SESSION_ROUTE = re.compile(r"^/api/(?:claude-code|board)/sessions/([^/]+)/(transcript|exchange|plan-picker|permission-prompt)$")
_PAST = re.compile(r"^/api/claude-code/projects/([^/]+)/resume-sessions$")
_CONVERSATIONS = re.compile(r"^/api/skill-repo/skills/([^/]+)/conversations$")

CHIEF_SID = "c41ef000-1111-2222-3333-444455556666"
LANE_SID = "1a2b3c4d-aaaa-bbbb-cccc-ddddeeeeffff"
TWIN_SID = "1a2b9999-aaaa-bbbb-cccc-ddddeeeeffff"


def row(sid: str, **fields: Any) -> Dict[str, Any]:
    base = {
        "session_id": sid, "kind": "pty", "agent": "claude", "label": "", "project_dir": "<root>/demo",
        "name": "", "live_title": "", "prompt_title": "", "manual_title": "", "model": "Opus",
        "board_status": "working", "board_age_seconds": 120,
    }
    base.update(fields)
    return base


def card(sid: str, status: str = "working", **fields: Any) -> Dict[str, Any]:
    base = {"session_id": sid, "status": status, "decision": None, "age_seconds": 120,
            "summary": {"kind": "doing", "text": None, "needs": None, "pr": None}}
    base.update(fields)
    return base


def entry(kind: str, text: str, offset: int, **fields: Any) -> Dict[str, Any]:
    return {"kind": kind, "text": text, "offset": offset, **fields}


class Transcript:
    """One session's history as the transcript route reads it: entries at
    byte offsets, a ``log_id`` and a size (the end of the file)."""

    def __init__(self, log_id: str = "log0000000000001") -> None:
        self.log_id = log_id
        self.entries: List[Dict[str, Any]] = []
        self.size = 0
        # The route's ``activity``: the Chat strip's line for the turn in progress.
        self.activity: Optional[Dict[str, Any]] = None

    def add(self, kind: str, text: str, **fields: Any) -> int:
        offset = self.size
        self.entries.append(entry(kind, text, offset, **fields))
        self.size += len(text.encode("utf-8")) + 100
        return offset

    def page(self, limit: int, before: Optional[int] = None) -> Dict[str, Any]:
        """The route's backwards page: the last ``limit`` conversation turns
        before ``before``, and the offset the next older page reads before."""
        kept = [dict(e) for e in self.entries if before is None or e["offset"] < before]
        turns = [i for i, e in enumerate(kept) if e["kind"] in ("user", "assistant") and not e.get("sidechain")]
        start = turns[-limit] if len(turns) > limit else 0
        return {"available": True, "source": "native", "reason": None, "log_id": self.log_id,
                "entries": kept[start:], "next_cursor": kept[start]["offset"] if start else None,
                "tail": self.size, "size": self.size, "activity": self.activity}

    def tail(self, after: int) -> Dict[str, Any]:
        if after > self.size:
            return {"available": True, "log_id": self.log_id, "reset": True, "changed": True,
                    "entries": [], "pending": [], "tail": after, "size": self.size, "activity": self.activity}
        new = [dict(e) for e in self.entries if e["offset"] >= after]
        return {"available": True, "log_id": self.log_id, "reset": False, "changed": bool(new),
                "entries": new, "pending": [], "tail": self.size, "size": self.size, "activity": self.activity}


class FakeLauncher:
    def __init__(self) -> None:
        self.down = False
        self.calls: List[Tuple[str, Dict[str, Any]]] = []
        self.sessions: List[Dict[str, Any]] = []
        self.stale = False
        self.host_available = True
        self.cards: List[Dict[str, Any]] = []
        self.owner_items: List[Dict[str, Any]] = []
        # Whole answers of the plain read routes, by path.
        self.records: Dict[str, Dict[str, Any]] = {}
        self.backlog: List[Dict[str, Any]] = []
        self.chief_plan: Dict[str, Any] = {"state": "empty"}
        # A restarted webapp: both Board sections stay empty until a view-marked
        # read starts the refresh, and ``cold_reads`` further reads later it lands.
        self.cold = False
        self.cold_reads = 1
        self.refresh_error: Optional[str] = None
        self.refresh_starts = 0
        self.transcripts: Dict[str, Transcript] = {}
        self.unreadable: Dict[str, str] = {}
        self.exchanges: Dict[str, Dict[str, Any]] = {}
        self.pickers: Dict[str, Dict[str, Any]] = {}
        self.permissions: Dict[str, Dict[str, Any]] = {}
        self.skills: List[Dict[str, Any]] = []
        self.life_os_available = True
        self.conversations: Dict[str, List[Dict[str, Any]]] = {}
        self.search_results: List[Dict[str, Any]] = []
        self.apps: List[Dict[str, Any]] = []
        self.past: Dict[str, List[Dict[str, Any]]] = {}
        self.writes: List[Tuple[str, Dict[str, Any]]] = []
        self.answers: Dict[str, Union[Tuple[int, Dict[str, Any]], Exception]] = {}
        # Called with each write before it is answered: a test's stand-in for
        # what the session does next, such as replying to a message.
        self.on_write: Optional[Callable[[str, Dict[str, Any]], None]] = None

    def post(self, path: str, body: Mapping[str, Any]) -> Tuple[int, Dict[str, Any]]:
        self.writes.append((path, dict(body)))
        if not is_write_route(path):
            raise AssertionError(f"the connector wrote to a route it may not call: {path}")
        if self.down:
            raise LauncherUnreachable("connection refused")
        if self.on_write is not None:
            self.on_write(path, dict(body))
        answer = self.answers.get(path, self.answers.get(path.rsplit("/", 1)[-1], (200, {})))
        if isinstance(answer, Exception):
            raise answer
        return answer

    @property
    def paths(self) -> List[str]:
        return [path for path, _ in self.calls]

    def _board_loaded(self, params: Mapping[str, Any]) -> bool:
        """The webapp's single flight: a view-marked read starts one refresh,
        later reads count it down, and one that fails stays failed."""
        if not self.cold:
            return True
        if params.get("view") and not self.refresh_starts:
            self.refresh_starts = 1
            return False
        if self.refresh_starts and not self.refresh_error:
            self.cold_reads -= 1
            if self.cold_reads <= 0:
                self.cold = False
                return True
        return False

    def _session_alive(self, sid: str) -> bool:
        return any(r["session_id"] == sid for r in self.sessions)

    def get(self, path: str, params: Optional[Mapping[str, Any]] = None) -> Dict[str, Any]:
        params = dict(params or {})
        self.calls.append((path, params))
        if not is_read_route(path):
            raise AssertionError(f"the connector asked for a route it may not call: {path}")
        if self.down:
            raise LauncherUnreachable("connection refused")
        if path == "/api/claude-code/sessions":
            body = {"sessions": [dict(r) for r in self.sessions], "chief_questions": None, "owner_checks": None}
            if self.stale:
                body.update(stale=True, age_seconds=30)
            return body
        if path == "/api/board":
            loaded = self._board_loaded(params)
            return {
                "columns": {"backlog": [dict(c) for c in self.backlog],
                            "claude_turn": [c for c in self.cards if c["status"] not in
                                            ("stalled", "awaiting-decision", "awaiting-input")],
                            "your_turn": [c for c in self.cards if c["status"] in
                                          ("stalled", "awaiting-decision", "awaiting-input")]},
                "live_sessions": {"available": self.host_available, "error": None},
                "owner_checks": {"available": loaded, "items": self.owner_items if loaded else [],
                                 "error": None if loaded else self.refresh_error},
                "github": {"available": loaded, "error": None if loaded else self.refresh_error},
            }
        if path in self.records:
            return dict(self.records[path])
        if path == "/api/board/chief-plan":
            return dict(self.chief_plan)
        found = _SESSION_ROUTE.match(path)
        if found:
            sid, what = found.groups()
            if not self._session_alive(sid):
                reason = "session_not_found" if self.host_available else "session_host_unreachable"
                return {"available": False, "reason": reason, "entries": []}
            if what == "transcript":
                if sid in self.unreadable:
                    return {"available": False, "reason": self.unreadable[sid], "entries": []}
                t = self.transcripts.setdefault(sid, Transcript())
                if "after" in params:
                    return t.tail(int(params["after"]))
                before = params.get("before")
                return t.page(int(params.get("limit", 40)), None if before is None else int(before))
            if what == "exchange":
                return self.exchanges.get(sid, {"available": False, "reason": "no_transcript"})
            if what == "plan-picker":
                return self.pickers.get(sid, {"available": True, "showing": False})
            return self.permissions.get(sid, {"available": True, "showing": False})
        if path == "/api/skill-repo/skills":
            return {"skills": self.skills, "available": self.life_os_available}
        found = _CONVERSATIONS.match(path)
        if found:
            skill = found.group(1)
            if skill not in self.conversations:
                raise LauncherError(404, "no such skill")
            rows = self.conversations[skill]
            return {"skill": skill, "available": True, "conversations": rows}
        if path == "/api/skill-repo/conversations/search":
            return {"available": True, "query": params.get("q"), "results": self.search_results}
        if path == "/api/apps":
            return {"apps": [dict(a) for a in self.apps]}
        found = _PAST.match(path)
        if found:
            app_id = found.group(1)
            if app_id not in self.past:
                raise LauncherError(404, f"unknown project {app_id}")
            return {"available": True, "reason": None, "sessions": [dict(s) for s in self.past[app_id]]}
        raise AssertionError(f"unhandled fake route {path}")

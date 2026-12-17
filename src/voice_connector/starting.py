"""The write tools that open sessions: ``start_session``,
``list_past_conversations``, ``resume_session``, ``start_chief``,
``new_conversation`` and ``resume_conversation``.

A project is a Coding row from ``/api/apps`` (``kind == "claude-code"``),
named by its id or its name. A conversation is named by its number in the
list the tool spoke, or by its title; its id is never spoken.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from src.voice_connector import life_os
from src.voice_connector.answers import (
    VoiceToolError,
    clip,
    pick,
    read,
    refused,
    short_id,
    write,
)
from src.voice_connector.launcher import Fetch, LauncherError, Post

APPS = "/api/apps"
CODING = "claude-code"
CHIEF_ENSURE = "/api/board/chief/ensure"
DEFAULT_AGENT = "claude"
#: Past conversations spoken per answer, newest first.
PAST_SPOKEN = 15

BEHIND = ("{name} is behind its remote, so no session was started. Pull it first, "
          "or start it from the launcher.")
CHANGED = "That conversation changed since it was listed. List the conversations again."


def _projects(fetch: Fetch) -> List[Dict[str, Any]]:
    body = read(fetch, APPS)
    return [a for a in body.get("apps") or [] if isinstance(a, dict) and a.get("kind") == CODING and a.get("id")]


def resolve_project(fetch: Fetch, ref: str) -> Dict[str, Any]:
    wanted = " ".join(str(ref or "").split()).lower()
    if not wanted:
        raise VoiceToolError("Say which project.")
    rows = _projects(fetch)
    for key in ("id", "name"):
        found = [r for r in rows if str(r.get(key) or "").strip().lower() == wanted]
        if len(found) == 1:
            return found[0]
    names = [str(r.get("name") or r["id"]) for r in rows]
    shown = "; ".join(names[:10]) + (f"; and {len(names) - 10} more" if len(names) > 10 else "")
    raise VoiceToolError(f"No project is called {ref}. The projects are: {shown}.")


def _model(agent: str, model: Optional[str]) -> str:
    """``provider:value`` as the launch routes take it; a bare value is the agent's."""
    value = " ".join(str(model or "").split()).lower()
    if not value:
        return ""
    return value if ":" in value else f"{agent}:{value}"


def _launch_refusal(exc: LauncherError, name: str) -> VoiceToolError:
    detail = exc.detail.lower()
    if exc.status == 409 and "behind" in detail:
        return VoiceToolError(BEHIND.format(name=name))
    if exc.status == 409 and "no longer offered" in detail:
        return VoiceToolError(CHANGED)
    if exc.status == 400 and "model" in detail:
        return VoiceToolError(f"That model is not valid for that agent: {clip(exc.detail, 160)}.")
    return refused(exc)


def _started(project: str, launched: Dict[str, Any], what: str) -> Dict[str, Any]:
    session = launched.get("session") or {}
    sid = short_id(session.get("session_id"))
    return {
        "project": project,
        "session": sid,
        "message": f"Started {what} in {project}." + (f" Its short id is {sid}." if sid else ""),
    }


def start_session(
    fetch: Fetch, post: Post, project: str, agent: Optional[str] = None,
    model: Optional[str] = None, effort: Optional[str] = None,
) -> Dict[str, Any]:
    """A new coding session. A repo behind its remote is reported, never
    overridden: the body carries no ``ignore_behind``."""
    row = resolve_project(fetch, project)
    name = str(row.get("name") or row["id"])
    chosen = " ".join(str(agent or DEFAULT_AGENT).split()).lower()
    body: Dict[str, Any] = {"mode": "pty", "agent": chosen}
    if _model(chosen, model):
        body["model"] = _model(chosen, model)
    if effort:
        body["effort"] = " ".join(str(effort).split()).lower()
    try:
        _status, launched = write(post, f"/api/apps/{row['id']}/launch", body)
    except LauncherError as exc:
        raise _launch_refusal(exc, name) from exc
    return _started(name, launched, f"a {chosen} session")


def _past(fetch: Fetch, row: Dict[str, Any]) -> List[Dict[str, Any]]:
    body = read(fetch, f"/api/claude-code/projects/{row['id']}/resume-sessions")
    if not body.get("available"):
        raise VoiceToolError("The past conversations cannot be read right now.")
    return [s for s in body.get("sessions") or [] if isinstance(s, dict) and s.get("id")]


def list_past_conversations(fetch: Fetch, project: str) -> Dict[str, Any]:
    """A project's past Claude conversations, newest first; no live session needed."""
    row = resolve_project(fetch, project)
    name = str(row.get("name") or row["id"])
    past = _past(fetch, row)
    if not past:
        return {"project": name, "conversations": [], "message": f"{name} has no past conversations."}
    answer: Dict[str, Any] = {
        "project": name,
        "conversations": [
            {"number": i + 1, "date": str(s.get("updated_at") or "")[:10], "title": clip(s.get("title") or "untitled", 120)}
            for i, s in enumerate(past[:PAST_SPOKEN])
        ],
    }
    if len(past) > PAST_SPOKEN:
        answer["message"] = f"The newest {PAST_SPOKEN} of {len(past)}."
    return answer


def resume_session(fetch: Fetch, post: Post, project: str, conversation: str) -> Dict[str, Any]:
    """A new Claude session resumed on one past conversation of a project."""
    row = resolve_project(fetch, project)
    name = str(row.get("name") or row["id"])
    chosen = pick(_past(fetch, row)[:PAST_SPOKEN], conversation, lambda s: s.get("title"), "conversation")
    try:
        _status, launched = write(post, f"/api/apps/{row['id']}/launch",
                                  {"mode": "pty", "agent": DEFAULT_AGENT, "resume_id": chosen["id"]})
    except LauncherError as exc:
        raise _launch_refusal(exc, name) from exc
    return _started(name, launched, f"a session resuming {clip(chosen.get('title') or 'that conversation', 80)}")


def start_chief(post: Post) -> Dict[str, Any]:
    """Make sure the chief runs. Never ``fresh`` or ``restart``: a live
    chief is kept, a dead one comes back on its own conversation when it can."""
    try:
        _status, body = write(post, CHIEF_ENSURE, {"resume": True})
    except LauncherError as exc:
        raise refused(exc) from exc
    sid = short_id(body.get("session_id"))
    if not body.get("spawned"):
        message = f"The chief is already running, short id {sid}."
    elif body.get("resumed"):
        message = f"Started the chief on its last conversation, short id {sid}."
    else:
        message = f"Started a fresh chief, short id {sid}."
    return {"session": sid, "message": message}


def new_conversation(fetch: Fetch, post: Post, skill: str, model: Optional[str] = None) -> Dict[str, Any]:
    chosen = life_os.resolve_skill(life_os.skills(fetch), skill)
    name = str(chosen.get("name") or chosen["id"])
    body: Dict[str, Any] = {"mode": "pty"}
    if _model(DEFAULT_AGENT, model):
        body["model"] = _model(DEFAULT_AGENT, model)
    try:
        _status, launched = write(post, f"{life_os.SKILLS}/{chosen['id']}/launch", body)
    except LauncherError as exc:
        if exc.status == 400 and "model" in exc.detail.lower():
            raise VoiceToolError(f"That model cannot be used there: {clip(exc.detail, 160)}.") from exc
        raise refused(exc) from exc
    return _started(name, launched, "a new conversation")


def _opened(name: str, launched: Dict[str, Any], title: str) -> Dict[str, Any]:
    sid = short_id((launched.get("session") or {}).get("session_id"))
    if launched.get("conversation_action") == "open":
        return {"skill": name, "session": sid, "already_open": True,
                "message": f"That conversation is already open in session {sid}."}
    return {"skill": name, "session": sid,
            "message": f"Resumed {title} in {name}." + (f" Its short id is {sid}." if sid else "")}


def resume_conversation(fetch: Fetch, post: Post, skill: str, conversation: Optional[str] = None) -> Dict[str, Any]:
    """Resume a named Life OS conversation, or the newest when none is named;
    one already open answers with its session instead."""
    chosen = life_os.resolve_skill(life_os.skills(fetch), skill)
    name = str(chosen.get("name") or chosen["id"])
    base = f"{life_os.SKILLS}/{chosen['id']}/conversations"
    if not str(conversation or "").strip():
        try:
            _status, launched = write(post, f"{base}/resume-latest", {"mode": "pty"})
        except LauncherError as exc:
            if exc.status == 409:
                return {"skill": name, "message": f"{name} has no conversation to resume: {clip(exc.detail, 160)}"}
            raise refused(exc) from exc
        return _opened(name, launched, "the newest conversation")
    listing = read(fetch, base)
    rows = [c for c in listing.get("conversations") or [] if isinstance(c, dict)]
    if not rows:
        return {"skill": name, "message": f"{name} has no conversations yet."}
    row = pick(rows[:life_os.CONVERSATIONS_SPOKEN], conversation,
               lambda c: c.get("title") or c.get("topic") or c.get("slug"), "conversation")
    title = clip(row.get("title") or row.get("topic") or row.get("slug") or "that conversation", 80)
    if not row.get("resumable"):
        raise VoiceToolError(f"{title} cannot be resumed; it can only be read.")
    capture = {key: row.get(key) or "" for key in ("path", "revision", "agent", "sid")}
    try:
        _status, launched = write(post, f"{base}/launch", {
            "action": "resume", "keep_model": True, "capture": capture, "mode": "pty", "open_if_running": True,
        })
    except LauncherError as exc:
        if exc.status == 409 and any(w in exc.detail.lower() for w in ("changed", "match", "capture")):
            raise VoiceToolError(CHANGED) from exc
        raise refused(exc) from exc
    return _opened(name, launched, title)

"""The Life OS read tools: ``list_skills``, ``list_conversations`` and
``search_conversations``, each over its launcher route.

A skill is named by its id or by a name that matches exactly one skill; an
unknown or ambiguous name lists the candidates, as a session name does.
Conversation ids are long and never spoken: a conversation is told by its
date and title.
"""

from __future__ import annotations

from typing import Any, Dict, List

from src.voice_connector.answers import VoiceToolError, clip, read
from src.voice_connector.launcher import Fetch

SKILLS = "/api/life-os/skills"  # term-app-exempt: the Life OS API path
SEARCH = "/api/life-os/conversations/search"  # term-app-exempt: the Life OS API path

#: Conversations spoken per answer, newest first: a voice list, not an archive.
CONVERSATIONS_SPOKEN = 15
SEARCH_LIMIT = 10
_SUMMARY_CAP = 200
# The search route refuses a longer query.
_QUERY_CAP = 200


def skills(fetch: Fetch) -> List[Dict[str, Any]]:
    body = read(fetch, SKILLS)
    if body.get("available") is False:
        raise VoiceToolError("Life OS is not available on this PC.")
    return [s for s in body.get("skills") or [] if isinstance(s, dict) and s.get("id")]


def _day(value: Any) -> str:
    return str(value or "")[:10]


def list_skills(fetch: Fetch) -> Dict[str, Any]:
    found = skills(fetch)
    if not found:
        return {"skills": [], "message": "There are no Life OS skills."}
    ordered = sorted(found, key=lambda s: str(s.get("last_used") or ""), reverse=True)
    return {
        "skills": [
            {
                "id": str(s["id"]),
                "name": str(s.get("name") or s["id"]),
                "last_used": _day(s.get("last_used")),
                "favorite": bool(s.get("is_favorite")),
                "has_conversations": bool(s.get("has_conversations")),
            }
            for s in ordered
        ]
    }


def resolve_skill(skills: List[Dict[str, Any]], ref: str) -> Dict[str, Any]:
    wanted = " ".join(str(ref or "").split()).lower()
    if not wanted:
        raise VoiceToolError("Say which skill.")
    by_id = [s for s in skills if str(s["id"]).lower() == wanted]
    if len(by_id) == 1:
        return by_id[0]
    by_name = [s for s in skills if str(s.get("name") or "").strip().lower() == wanted]
    if len(by_name) == 1:
        return by_name[0]
    names = "; ".join(str(s.get("name") or s["id"]) for s in (by_name or skills))
    if by_name:
        raise VoiceToolError(f"More than one skill is called that: {names}. Say its id.")
    raise VoiceToolError(f"No skill is called {ref}. The skills are: {names}.")


def list_conversations(fetch: Fetch, skill: str) -> Dict[str, Any]:
    chosen = resolve_skill(skills(fetch), skill)
    body = read(fetch, f"{SKILLS}/{chosen['id']}/conversations")
    name = str(chosen.get("name") or chosen["id"])
    rows = [c for c in body.get("conversations") or [] if isinstance(c, dict)]
    if not body.get("available") or not rows:
        return {"skill": name, "conversations": [], "message": f"{name} has no conversations yet."}
    out = [
        {
            "number": i + 1,
            "date": _day(c.get("last_interaction") or c.get("date")),
            "title": clip(c.get("title") or c.get("topic") or c.get("slug") or "untitled", 120),
            "summary": clip(c.get("summary") or c.get("decisions") or "", _SUMMARY_CAP),
            "resumable": bool(c.get("resumable")),
        }
        for i, c in enumerate(rows[:CONVERSATIONS_SPOKEN])
    ]
    answer: Dict[str, Any] = {"skill": name, "conversations": out}
    if len(rows) > CONVERSATIONS_SPOKEN:
        answer["message"] = f"The newest {CONVERSATIONS_SPOKEN} of {len(rows)}."
    return answer


def search_conversations(fetch: Fetch, query: str) -> Dict[str, Any]:
    text = " ".join(str(query or "").split())
    if not text:
        raise VoiceToolError("Say what to search for.")
    body = read(fetch, SEARCH, {"q": text[:_QUERY_CAP], "limit": SEARCH_LIMIT})
    if body.get("available") is False:
        return {"results": [], "message": "Conversation search is not available right now."}
    results = [r for r in body.get("results") or [] if isinstance(r, dict)]
    if not results:
        return {"results": [], "message": "No conversation matches that."}
    return {
        "results": [
            {
                "skill": str(r.get("skill") or ""),
                "date": _day(r.get("date") or r.get("last_interaction")),
                "title": clip(r.get("title") or r.get("topic") or "untitled", 120),
                "summary": clip(r.get("snippet") or r.get("summary") or "", _SUMMARY_CAP),
            }
            for r in results
        ]
    }

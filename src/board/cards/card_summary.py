"""What a Board session card says about itself: one line on what the session
is doing or why it stopped, what it needs from the owner, its issue and PR.

Every fact comes from what the launcher already reads: the transcript tail the
card's status derivation shares (:class:`src.board.live.transcript.ExchangeTail`),
Claude Code's own ``pr-link`` records in that tail, and the active-issue
markers the Board poll reads anyway. No model call.

A line that cannot be established is ``None`` and the card says "no summary";
it is never guessed, and never an earlier turn's line: the line is the newest
assistant text *after* the newest typed prompt, so a turn that has written
nothing yet has no line.

The tail read is cached per transcript, so the 5 s Board poll pays one
``os.stat`` per card and reads a transcript only when it changed. A working
session writes constantly, so while a card stays in the working phase its line
is re-read at most every :data:`_DOING_REFRESH_SECONDS`.
"""

from __future__ import annotations

import os
import re
import time
from typing import Any, Dict, List, Optional, Tuple

from src.board.cards import card_status
from src.board.live.active_issue_claims import CLAIM_DEAD
from src.board.live.pending_decision import pending_decision_in
from src.board.live.transcript import ExchangeTail
from src.board.live.transcript_exchange import _assistant_text, typed_user_kind

SUMMARY_DOING = "doing"
SUMMARY_STOPPED = "stopped"

# A working session appends to its transcript every few seconds; re-reading
# 256 KB on each 5 s poll for every working card is the cost this cache
# exists to avoid, and a line a few seconds behind is still this turn's.
_DOING_REFRESH_SECONDS = 20.0

# One phone line and a little more: the drawer holds the full reply.
_LINE_CAP = 160

_MARKUP_LEAD_RE = re.compile(r"^(?:#{1,6}\s+|>\s*|[-*+]\s+|\d+[.)]\s+)+")
_EMPHASIS_RE = re.compile(r"(\*\*|__|`)")
_SPACE_RE = re.compile(r"\s+")
_RULE_RE = re.compile(r"^[-*_=\s]{3,}$")

# transcript path -> ((size, mtime_ns, phase), monotonic stamp, (line, pr)).
_Entry = Tuple[Tuple[int, int, str], float, Tuple[Optional[str], Optional[Dict[str, Any]]]]
_CACHE: Dict[str, _Entry] = {}


def summary_phase(status: str) -> str:
    """``stopped`` once the agent's turn is over, else ``doing``."""
    return SUMMARY_STOPPED if status in card_status.TURN_ENDED else SUMMARY_DOING


def summary_line(text: str) -> Optional[str]:
    """The first line of a reply worth showing on a card, markup stripped.

    A heading alone ("## Summary") says little, so the first plain line wins
    and a heading is used only when the reply has nothing else. Code fences,
    tables and rules are skipped.
    """
    heading: Optional[str] = None
    in_fence = False
    for raw in text.splitlines():
        line = raw.strip()
        if line.startswith("```"):
            in_fence = not in_fence
            continue
        if in_fence or not line or line.startswith("|") or _RULE_RE.match(line):
            continue
        is_heading = line.startswith("#")
        clean = _SPACE_RE.sub(" ", _EMPHASIS_RE.sub("", _MARKUP_LEAD_RE.sub("", line))).strip()
        if not clean:
            continue
        if is_heading:
            heading = heading or clean
            continue
        return _cap_line(clean)
    return _cap_line(heading) if heading else None


def _cap_line(line: str) -> str:
    if len(line) <= _LINE_CAP:
        return line
    cut = line[:_LINE_CAP].rsplit(" ", 1)[0] or line[:_LINE_CAP]
    return cut.rstrip(" ,;:.") + "…"


def _pr_of(obj: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    number, url = obj.get("prNumber"), obj.get("prUrl")
    if not isinstance(number, int) or not isinstance(url, str) or not url.startswith("https://"):
        return None
    return {"number": number, "url": url}


def _is_typed_prompt(obj: Dict[str, Any]) -> bool:
    msg = obj.get("message")
    content = msg.get("content") if isinstance(msg, dict) else None
    if not isinstance(content, str):
        return False  # tool results ride as content lists
    stripped = content.strip()
    return bool(stripped) and typed_user_kind(obj, stripped) == "typed"


def scan_tail(objects: List[Dict[str, Any]]) -> Tuple[Optional[str], Optional[Dict[str, Any]]]:
    """``(line, pr)`` from a transcript tail, oldest object first.

    ``line`` is the newest main-thread assistant text written after the newest
    typed prompt, or ``None`` when this turn has written none. ``pr`` is the
    newest ``pr-link`` record anywhere in the tail.
    """
    line: Optional[str] = None
    line_done = False
    pr: Optional[Dict[str, Any]] = None
    for obj in reversed(objects):
        kind = obj.get("type")
        if kind == "pr-link":
            pr = pr or _pr_of(obj)
        elif not line_done and not obj.get("isSidechain"):
            if kind == "assistant":
                msg = obj.get("message")
                text = _assistant_text(msg.get("content") if isinstance(msg, dict) else None)
                if text:
                    line, line_done = summary_line(text), True
            elif kind == "user" and _is_typed_prompt(obj):
                line_done = True
        if line_done and pr is not None:
            break
    return line, pr


def cached_scan(
    tail: ExchangeTail, phase: str, *, now: Optional[float] = None,
) -> Optional[Tuple[Optional[str], Optional[Dict[str, Any]]]]:
    """:func:`scan_tail` for one card, from the cache while its transcript is
    unchanged; ``None`` when the transcript cannot be read."""
    path = str(tail.path or "")
    if not path:
        return None
    try:
        st = os.stat(path)
    except OSError:
        _CACHE.pop(path, None)
        return None
    now = time.monotonic() if now is None else now
    key = (st.st_size, st.st_mtime_ns, phase)
    hit = _CACHE.get(path)
    if hit is not None and (
        hit[0] == key
        or (phase == SUMMARY_DOING and hit[0][2] == SUMMARY_DOING
            and now - hit[1] < _DOING_REFRESH_SECONDS)
    ):
        return hit[2]
    result = scan_tail(tail.objects())
    _CACHE[path] = (key, now, result)
    return result


def prune_to_rows(state_rows: Dict[str, Any]) -> None:
    """Drop cache entries whose transcript no state row names any more."""
    live_paths = {
        str(row.get("transcript_path"))
        for row in list(state_rows.values())
        if isinstance(row, dict) and row.get("transcript_path")
    }
    for gone in set(_CACHE) - live_paths:
        _CACHE.pop(gone, None)


def owner_need(status: str, decision: Optional[str], tail: ExchangeTail) -> Optional[str]:
    """What a Your-turn card needs from the owner, from its declared status
    and decision; ``None`` for a card that needs nobody."""
    if status not in card_status.NEEDS_HUMAN:
        return None
    if status == card_status.STALLED:
        return "A look: its background task has run past the stall threshold"
    if status == card_status.AWAITING_INPUT:
        return "Your reply"
    if decision == "plan":
        return "Approve or revise its plan"
    if decision == "permission":
        return "Allow or deny a permission prompt"
    if decision == "question":
        call = pending_decision_in(tail)
        questions = (call or {}).get("input", {}).get("questions")
        first = questions[0] if isinstance(questions, list) and questions else None
        text = first.get("question") if isinstance(first, dict) else None
        if isinstance(text, str) and text.strip():
            return "An answer: " + _cap_line(_SPACE_RE.sub(" ", text.strip()))
        return "An answer to its question"
    return "A decision"


def card_summary(
    status: str, decision: Optional[str], tail: ExchangeTail, agent: Any,
) -> Optional[Dict[str, Any]]:
    """The card's ``summary`` block, or ``None`` for an agent whose
    conversation the launcher cannot read (the card keeps today's row).

    ``text`` is ``None`` when the line could not be established: no
    transcript, an unreadable one, an ``unknown`` status, or a turn that has
    written nothing yet.
    """
    if str(agent or "claude").lower() != "claude":
        return None
    phase = summary_phase(status)
    scanned = None if status == card_status.UNKNOWN else cached_scan(tail, phase)
    line, pr = scanned if scanned is not None else (None, None)
    return {
        "kind": phase,
        "text": line,
        "needs": owner_need(status, decision, tail),
        "pr": pr,
    }


def lane_issues(rows: Dict[str, Any], claim_states: Dict[str, str]) -> Dict[str, str]:
    """Launcher session id -> ``repo#N`` for every active-issue marker whose
    owner session is named and whose claim is not provably dead."""
    out: Dict[str, str] = {}
    for key, row in rows.items():
        if claim_states.get(key) == CLAIM_DEAD or not isinstance(row, dict):
            continue
        owner = row.get("owner_session_id")
        repo, number = row.get("repo"), row.get("number")
        if isinstance(owner, str) and owner and isinstance(repo, str) and isinstance(number, int):
            out[owner] = f"{repo.strip()}#{number}"
    return out

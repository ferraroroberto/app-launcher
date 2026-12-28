"""The decision calls a session waits on, in the order its terminal asks them.

A turn can hold more than one: ``AskUserQuestion`` takes at most four
questions, so a longer round arrives as parallel calls of one message. Claude
Code shows the first, and the next only once that one is answered (probed on
2.1.358; Esc dismisses them all). So the call to answer is the oldest one
waiting, never the newest: keys typed for a later call would land in the
picker of the first.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

from src.board.live.transcript import PENDING_DECISION_TOOL_NAMES, ExchangeTail
from src.session_view.screen import agy_question, copilot_ask


def pending_decision_calls(transcript_path: Any) -> List[Dict[str, Any]]:
    """Every decision call waiting at the transcript's end, the one on screen
    first, each as ``{"id", "name", "input"}``.

    Empty means *not established*, and covers both "nothing pending" and
    "couldn't read the tail" on purpose: the one caller is a send-time gate
    that types keystrokes into a live agent, where either answer must stop
    the send.
    """
    if not transcript_path:
        return []
    return pending_decisions_in(ExchangeTail(transcript_path))


def pending_decision_in(tail: ExchangeTail) -> Optional[Dict[str, Any]]:
    """The waiting call the terminal is showing, over a tail already in hand,
    so a Board card that read its tail for its status pays no second read."""
    return next(iter(pending_decisions_in(tail)), None)


def pending_decisions_in(tail: ExchangeTail) -> List[Dict[str, Any]]:
    """:func:`pending_decision_calls` over a tail already in hand.

    The newest unresolved call and any other its own message made. An
    unresolved call of an older message belongs to an interrupted turn: the
    agent writes no new message while one still waits. Sub-agent (sidechain)
    traffic is skipped: a question the user is asked is the main thread's.
    """
    launched: List[Tuple[str, Dict[str, Any]]] = []
    completed: "set[str]" = set()
    for obj in tail.objects():
        if obj.get("isSidechain") or obj.get("type") not in ("assistant", "user"):
            continue
        msg = obj.get("message")
        content = msg.get("content") if isinstance(msg, dict) else None
        if not isinstance(content, list):
            continue
        for block in content:
            if not isinstance(block, dict):
                continue
            if block.get("type") == "tool_use" and isinstance(block.get("id"), str):
                launched.append((str(msg.get("id") or ""), block))
            elif block.get("type") == "tool_result" and isinstance(block.get("tool_use_id"), str):
                completed.add(block["tool_use_id"])
    waiting = [(mid, block) for mid, block in launched
               if block.get("name") in PENDING_DECISION_TOOL_NAMES and block["id"] not in completed]
    if waiting:
        newest = waiting[-1][0]
        # A message with no id cannot be matched to another call's.
        group = [block for mid, block in waiting if mid == newest] if newest else [waiting[-1][1]]
        return [_call(block) for block in group]
    # An Antigravity log has no Claude lines, a Claude one no agy steps, and
    # neither holds Copilot events.
    objects = tail.objects()
    other = agy_question.pending_call(objects) or copilot_ask.pending_call(objects)
    return [other] if other else []


def _call(block: Dict[str, Any]) -> Dict[str, Any]:
    raw = block.get("input")
    return {"id": block["id"], "name": str(block["name"]), "input": raw if isinstance(raw, dict) else {}}

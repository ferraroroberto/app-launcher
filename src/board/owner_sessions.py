"""Whose session a Board card is: the owner's own, or one the fleet runs.

A permission prompt is answered from the Board, or by voice, only for a
session the owner started or a channel session (a Telegram bridge the owner
runs, labelled as one wherever it is answered). The chief and its dispatched
lanes are never offered one: the chief does not approve prompts, and only the
owner's tap or spoken answer answers one. The chief's lanes are the session ids in its managed registry
(the file the chief writes at dispatch); a registry that can't be read means
ownership is unknown, and an unknown owner gets no answer buttons.
"""

from __future__ import annotations

import logging
from typing import AbstractSet, Any, Dict, List, Optional

logger = logging.getLogger(__name__)

# Channel sessions (a Telegram bridge) carry this label prefix.
CHANNEL_LABEL_PREFIX = "telegram:"

PERMISSION = "permission"


def is_channel(session: Dict[str, Any]) -> bool:
    """Whether ``session`` (a live session or its Board card) is a channel session."""
    return str(session.get("label") or "").startswith(CHANNEL_LABEL_PREFIX)


def channel_profile(session: Dict[str, Any]) -> Optional[str]:
    """A channel session's profile (``house`` for ``telegram:house``), else ``None``."""
    if not is_channel(session):
        return None
    return str(session.get("label") or "")[len(CHANNEL_LABEL_PREFIX):].strip() or None


def not_owner_reason(session: Dict[str, Any], managed: Optional[AbstractSet[str]]) -> Optional[str]:
    """``None`` when ``session`` (a live session or its Board card) is the
    owner's own or a channel session; otherwise why it isn't, or why that
    can't be told. ``managed`` is the chief's managed session ids, ``None``
    when unreadable. A channel session is known by its label, so an
    unreadable registry does not hide its prompts."""
    label = str(session.get("label") or "")
    if label == "chief" or (session.get("kind") == "pty" and session.get("name") == "chief"):
        return "This is the Chief's session"
    if is_channel(session):
        return None
    if managed is None:
        return "The chief's lane list can't be read, so this session's owner is unknown"
    if str(session.get("session_id") or "") in managed:
        return "This is a chief lane"
    return None


def keep_owner_permission_cards(
    cards: List[Dict[str, Any]], managed: Optional[AbstractSet[str]]
) -> None:
    """Clear ``decision: "permission"`` from every card that isn't the
    owner's own session, so only those carry a permission card. The status
    stays ``awaiting-decision``: the prompt is still on that screen."""
    for card in cards:
        if card.get("decision") != PERMISSION:
            continue
        reason = not_owner_reason(card, managed)
        if reason is not None:
            card["decision"] = None
            logger.debug("Board: no permission card for %s: %s", str(card.get("session_id"))[:8], reason)

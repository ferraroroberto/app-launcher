"""A live launcher PTY's own evidence, for a Board card with no hook state row.

Antigravity's ``fleet-session-state`` plugin writes the state row on the
lane's first turn (``PreInvocation``), so before that turn the merge has no
row to claim and the card read ``unknown`` with no age: a lane that never
started looked like one that was working. The session-host's PTY record is
the evidence that exists from the first frame, so :func:`fallback_status`
reads status and age from it until a row lands, and the hook row wins from
then on.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any, Dict, Optional, Tuple

from src._log_once import log_once
from src.board.cards import card_status
from src.board.live.state import parse_iso

logger = logging.getLogger(__name__)

# Agents whose state row appears only after the first turn. A Claude lane's
# row is written at session start, so an unmatched Claude lane really is
# unknown (its hooks never fired) and stays that way.
PTY_FALLBACK_AGENTS = frozenset({"antigravity"})

# Output this recent reads as a turn in flight. Antigravity repaints its
# spinner continuously while it works and goes silent at its prompt, so a few
# seconds of quiet separates the two; the window is only consulted before the
# first hook row exists, when the only output is the banner and the first turn.
OUTPUT_FRESH_SECONDS = 10

_LOGGED_AGENT_LANES: set[str] = set()
_LOGGED_CAP = 512


def _epoch_to_utc(raw: Any) -> Optional[datetime]:
    if isinstance(raw, bool) or not isinstance(raw, (int, float)) or raw <= 0:
        return None
    try:
        return datetime.fromtimestamp(float(raw), tz=timezone.utc)
    except (OverflowError, OSError, ValueError):
        return None


def session_started_at(sess: Dict[str, Any]) -> Optional[datetime]:
    """When a live session began. The session-host sends ``started_at`` as an
    epoch float; an ISO string (the shape older fixtures and some callers
    carry) is read too. ``None`` when it is neither."""
    raw = sess.get("started_at")
    return _epoch_to_utc(raw) or parse_iso(raw)


def fallback_status(
    sess: Dict[str, Any], now: datetime
) -> Optional[Tuple[str, datetime]]:
    """``(status, age-anchor)`` for a live PTY lane with no state row, or
    ``None`` when the PTY is not evidence enough (a detached or dead session,
    or an agent whose row is written at session start).

    ``working`` while the PTY is painting, ``idle`` once it has gone quiet; the
    anchor is the last output (or the start, when nothing has been painted),
    so the age reads "quiet for" and an empty lane shows a real age.
    """
    agent = str(sess.get("agent") or "claude").strip().lower()
    if agent not in PTY_FALLBACK_AGENTS or sess.get("kind") != "pty" or not sess.get("alive", True):
        return None
    last_output = _epoch_to_utc(sess.get("last_output_at"))
    anchor = last_output or session_started_at(sess)
    if anchor is None:
        return None
    sid = str(sess.get("session_id") or "")
    log_once(
        _LOGGED_AGENT_LANES, sid, _LOGGED_CAP, logger.info,
        "ℹ️ Board: %s lane %s has no hook state yet; status and age come from its PTY",
        agent, sid[:8],
    )
    fresh = last_output is not None and (now - last_output).total_seconds() <= OUTPUT_FRESH_SECONDS
    return (card_status.WORKING if fresh else card_status.IDLE), anchor

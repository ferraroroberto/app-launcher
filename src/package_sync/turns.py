"""The live session roster with each session's turn state, as the Board reads it."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List

from src import board


def with_turn_status(live: List[Dict[str, Any]], state_file: Path) -> List[Dict[str, Any]]:
    """Each row with ``turn_status``, the Board's card value; a session no card names has none (unknown)."""
    state = board.read_sessions_state(state_file)
    cards = board.merge_sessions(live, state["rows"])
    status = {card.get("session_id"): card.get("status") for card in cards if card.get("session_id")}
    return [{**row, "turn_status": status.get(row.get("session_id"))} for row in live]

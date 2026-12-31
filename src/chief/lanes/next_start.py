"""The Code tab's "Waiting to start": what the chief's drain would start next.

The answer is fleet-config's own rules, walked by
:mod:`src.chief.lanes.next_start_rows` in fleet-config's venv python. This module
runs that script and puts its facts into the words the card shows. A reading that
could not be made is ``state: unknown``, never an empty list.
"""

from __future__ import annotations

import json
import logging
import math
import subprocess
from pathlib import Path
from typing import Any, Dict, List, Optional

from src.chief.lanes.startable import CARD_FIELDS, admission_settings, run_script

logger = logging.getLogger(__name__)

_SCRIPT = Path(__file__).with_name("next_start_rows.py")
_PREFIX = "NEXT="

Answer = Dict[str, Any]


def _said(state: str, summary: str, empty: str, rows: Optional[List[Dict[str, Any]]] = None) -> Answer:
    return {"state": state, "summary": summary, "empty": empty, "rows": rows or []}


def unknown(why: str) -> Answer:
    """The answer when the reading could not be made; ``why`` goes to the log only."""
    logger.warning("⚠️ next lanes to start unknown: %s", why)
    return _said("unknown", "not known right now", "Could not read what starts next.")


def reason_words(facts: Optional[Dict[str, Any]]) -> str:
    """Why one row has not started, in plain words."""
    if facts is None:
        return "starts next"
    kind = facts["kind"]
    if kind == "cpu":
        return f"CPU busy, starts at {facts['limit']:g}% or below"
    if kind == "memory":
        return f"memory low, starts at {facts['limit']:g} GB free or more"
    if kind == "heavy":
        return "waits for a heavy lane"
    if kind == "lane":
        return f"waits for the {facts['repo']} lane"
    if kind == "merge":
        return f"waits for {facts['ref']} to merge"
    if kind == "unknown":
        return "machine load or limits could not be read"
    return "needs a brief" if facts["text"] == "no-brief" else facts["text"].replace("-", " ")


def held_words(facts: Dict[str, Any]) -> str:
    """The header's version of a hold: the reading beside its limit where there is one."""
    # Rounded away from the limit, so a held reading never prints as an allowed one.
    if facts["kind"] == "cpu":
        return f"CPU {math.ceil(facts['value'])}%, starts at {facts['limit']:g}% or below"
    if facts["kind"] == "memory":
        free = math.floor(facts["value"] * 10) / 10
        return f"{free:g} GB memory free, starts at {facts['limit']:g} GB or more"
    return reason_words(facts)


def describe(facts: Dict[str, Any]) -> Answer:
    """The script's facts as the card's summary line and rows."""
    if "error" in facts:
        return unknown(str(facts["error"]))
    rows = facts["rows"]
    parts = [f"{facts['lanes']} of {facts['cap']} lanes", f"{facts['free']} free"]
    # Only when nothing would start: a lane that can start answers the question itself.
    hold = facts["skip"] if not rows else (
        None if any(row["hold"] is None for row in rows) else rows[0]["hold"])
    if hold is not None:
        parts.append(f"held: {held_words(hold)}")
    empty = "No queued work can start now." if facts["free"] else "Every lane is in use."
    return _said("ok", " · ".join(parts), empty, [
        {"title": row["title"], "repo": row["repo"], "number": row["number"], "reason": reason_words(row["hold"])}
        for row in rows])


def read(cfg: Any, chief_sid: Optional[str], cards: List[Dict[str, Any]]) -> Answer:
    """What drain would start beside the live ``cards``, from one script run."""
    # The setting defaults to a sibling folder, so only its presence says this PC runs a chief.
    if not str(cfg.fleet_config_dir or "").strip() or not Path(cfg.fleet_config_dir).is_dir():
        return _said("off", "", "")
    if not cfg.chief_auto_drain:
        return _said("ok", "auto-drain is off", "Nothing starts on its own while auto-drain is off.")
    if cfg.chief_worker_cap == 0:
        return _said("ok", "worker cap is 0", "Nothing starts on its own while the worker cap is 0.")
    live = [{field: card.get(field) for field in CARD_FIELDS} for card in cards if card.get("alive") is True]
    stdin = json.dumps({"cards": live, "settings": admission_settings(cfg)})
    try:
        code, out, err = run_script(_SCRIPT, str(cfg.fleet_config_dir), str(cfg.chief_plan_file), stdin,
                                    {"APP_LAUNCHER_SESSION_ID": chief_sid or ""})
    except (OSError, subprocess.SubprocessError) as exc:
        return unknown(f"the check did not finish ({type(exc).__name__}: {exc})")
    for line in out.splitlines():
        if line.startswith(_PREFIX):
            return describe(json.loads(line[len(_PREFIX):]))
    detail = (err.strip().splitlines() or ["no output"])[-1]
    return unknown(f"the check exited {code} with no {_PREFIX} line: {detail}")

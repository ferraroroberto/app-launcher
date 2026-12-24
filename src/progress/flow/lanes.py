"""Read the fleet's lane files: who started which issue, and how its gate runs went.

fleet-config writes them and this only ever reads: ``lane-log.jsonl`` (one row
per finished lane), ``chief-managed.json`` (the chief's recent dispatches) and
``lane-events.jsonl`` (gate runs and steers of the last 30 days). A file that
is missing or unreadable raises :class:`LaneFileError`; a bad line is skipped
and logged.
"""

from __future__ import annotations

import json
import logging
from datetime import timedelta
from pathlib import Path
from typing import Any, Dict, Iterator, List

from src.progress.flow import store

logger = logging.getLogger(__name__)

LOG_NAME = "lane-log.jsonl"
EVENTS_NAME = "lane-events.jsonl"

GATE = "gate"
STEER = "steer"


class LaneFileError(RuntimeError):
    """A lane file could not be read, so what it holds is not known."""


def _text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except FileNotFoundError:
        raise LaneFileError(f"{path.name} is not there") from None
    except (OSError, UnicodeDecodeError) as exc:
        raise LaneFileError(f"{path.name} could not be read: {type(exc).__name__}") from exc


def _json_lines(path: Path) -> Iterator[Dict[str, Any]]:
    skipped = 0
    for line in _text(path).splitlines():
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except ValueError:
            row = None
        if isinstance(row, dict):
            yield row
        else:
            skipped += 1
    if skipped:
        logger.warning("⚠️ coding flow: %d unreadable lines skipped in %s", skipped, path.name)


def read_log(path: Path) -> List[Dict[str, Any]]:
    """Finished lanes; the start is the logged end less the logged minutes."""
    rows: List[Dict[str, Any]] = []
    for row in _json_lines(path):
        try:
            end = store.parse(row["ts"])
            start = end - timedelta(minutes=float(row["minutes"]))
            lane = {"repo": str(row["repo"]), "issue": int(row["issue"])}
        except (KeyError, TypeError, ValueError):
            logger.warning("⚠️ coding flow: a lane log row has no usable issue or time")
            continue
        rows.append({
            **lane,
            "lane_key": f"log:{lane['repo']}#{lane['issue']}@{row['ts']}",
            "started_at": store.stamp(start), "ended_at": store.stamp(end),
            "agent": row.get("agent"), "model": row.get("model"),
            "gate_reds": row.get("gate_reds"), "steers": row.get("steers"),
        })
    return rows


def read_chief_map(path: Path) -> List[Dict[str, Any]]:
    """The chief's dispatches; none carries an end, the lane log has that."""
    try:
        data = json.loads(_text(path))
    except ValueError as exc:
        raise LaneFileError(f"{path.name} is not valid JSON") from exc
    if not isinstance(data, dict):
        raise LaneFileError(f"{path.name} has an unknown shape")
    rows: List[Dict[str, Any]] = []
    for sid, mark in data.items():
        try:
            rows.append({
                "lane_key": f"chief:{sid}", "repo": str(mark["repo"]), "issue": int(mark["number"]),
                "started_at": store.stamp(store.parse(mark["dispatched_at"])), "ended_at": None,
                "agent": mark.get("agent"), "model": mark.get("model"), "gate_reds": None, "steers": None,
            })
        except (AttributeError, KeyError, TypeError, ValueError):
            continue  # a mark with no issue is a session the chief runs outside any issue
    return rows


def read_events(path: Path) -> List[Dict[str, Any]]:
    """The gate runs and steers, each with the checkout or session it belongs to."""
    rows: List[Dict[str, Any]] = []
    for row in _json_lines(path):
        kind = row.get("kind")
        if kind not in (GATE, STEER):
            continue
        try:
            ts = store.stamp(store.parse(row["ts"]))
        except (KeyError, AttributeError, ValueError):
            continue
        code = row.get("exit")
        rows.append({
            "ts": ts, "kind": kind, "subject": str(row.get("checkout_key") or row.get("sid") or ""),
            "label": str(row.get("label") or ""), "exit": code if isinstance(code, int) else None,
        })
    return rows

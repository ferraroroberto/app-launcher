"""The PC load alerts the owner has cleared: what the hub flags, minus what was seen.

The hub (:mod:`src.clients.hub_health`) keeps an exhaustion event in its verdict
for as long as its lookback lasts, so an alert already acted on would keep
reading "Needs action". A clear is kept here, on this machine and not in the hub
(``webapp/pc-load-cleared.json``, gitignored, atomically replaced), so it survives
a restart and changes only what the PC load window shows. The chief's
machine-critical feed and the night restart read the hub's own verdict.

What a clear covers:

* **An event** (the finding carries a ``ts``): that one event. The time is part
  of its id, so a later event of the same kind is a new alert.
* **A live condition** (a percent, a process, a disk): the stretch it is over its
  limit now. Once a confirmed reading no longer carries it the clear is dropped,
  so the next crossing shows. Every reading the launcher fetches is checked
  (:func:`observe`), and on the canonical instance the machine-critical watch
  fetches one every 30 s with no page open. Until it drops it is listed under
  ``still_over``, never passed off as fine.
* Either way only up to the level that was cleared: a watch that becomes an act shows.

A verdict that could not be confirmed is never touched: it drops no clear, and
no clear turns ``unknown`` into ``ok``. A file that cannot be read means nothing
is cleared, so the alerts show again.
"""

from __future__ import annotations

import logging
import re
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from src import runtime_files
from src._json_io import atomic_write_json, read_json_or

logger = logging.getLogger(__name__)

PROJECT_ROOT = Path(__file__).resolve().parents[2]
# Module-level so tests redirect it at a tmp_path (tests/conftest.py).
CLEARED_FILE = PROJECT_ROOT / "webapp" / "pc-load-cleared.json"

_RANK = {"ok": 0, "unknown": 1, "watch": 2, "act": 3}
_CLEARABLE = ("watch", "act")
# A disk finding names its drives only at the start of its sentence.
_DRIVES = re.compile(r"[A-Z]:(?:, [A-Z]:)*")
# A sheet, not a log: the rest show as the first ones are cleared.
_MAX_SHOWN = 8
# The hub appends its evidence to an event's sentence; a row shows the start of it.
_MAX_TEXT = 240
# A cleared event can leave one reading and come back in the next (a hub restart),
# so its clear outlives its absence. Far longer than the hub's lookback.
_EVENT_KEEP_S = 7 * 86400.0

_lock = threading.Lock()


class AlertGone(LookupError):
    """The alert asked to be cleared is not in the current reading."""


def _number(value: Any) -> Optional[float]:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def parse_findings(body: Dict[str, Any]) -> List[Dict[str, Any]]:
    """The hub's findings with a stable ``id`` each. A level this app does not
    know reads ``unknown``, so it can never be taken for fine."""
    rows = body.get("findings")
    out: List[Dict[str, Any]] = []
    for raw in rows if isinstance(rows, list) else []:
        if not isinstance(raw, dict):
            continue
        metric = str(raw.get("metric") or "alert")
        reason = " ".join(str(raw.get("reason") or metric).split())
        level, fix, event_ts = raw.get("level"), raw.get("fix"), _number(raw.get("ts"))
        parts = [metric]
        if raw.get("kind") == "process":
            parts += [str(raw.get("process")), str(raw.get("pid"))]
        elif raw.get("kind") == "disk":
            drives = _DRIVES.match(reason)
            parts += [drives.group(0)] if drives else []
        if event_ts is not None:
            parts.append(f"{event_ts:.3f}")
        out.append({
            "id": "|".join(parts),
            "level": level if isinstance(level, str) and level in _RANK else "unknown",
            "reason": reason[:_MAX_TEXT],
            "fix": fix[:_MAX_TEXT] if isinstance(fix, str) and fix.strip() else None,
            "event_ts": event_ts,
        })
    return out


def _read() -> Dict[str, Dict[str, Any]]:
    raw = read_json_or(CLEARED_FILE, {}, "cleared PC load alerts", expect=dict)
    return {k: v for k, v in raw.items() if isinstance(v, dict)}


def _save(clears: Dict[str, Dict[str, Any]]) -> None:
    runtime_files.make_dirs(CLEARED_FILE.parent)
    atomic_write_json(CLEARED_FILE, clears)


def _covers(clear: Optional[Dict[str, Any]], finding: Dict[str, Any]) -> bool:
    return clear is not None and _RANK[finding["level"]] <= _RANK.get(str(clear.get("level")), 0)


def clear(reading: Dict[str, Any], alert_id: str) -> None:
    """Clear one alert of ``reading``. Raises :class:`AlertGone` when it is not
    there, :class:`OSError` when it cannot be saved."""
    found = next((f for f in reading.get("findings") or []
                  if f["id"] == alert_id and f["level"] in _CLEARABLE), None)
    if found is None:
        raise AlertGone(alert_id)
    with _lock:
        _save({**_read(), alert_id: {"level": found["level"], "event_ts": found["event_ts"]}})
    logger.info("ℹ️ PC load alert cleared: %s (%s): %s", alert_id, found["level"], found["reason"])


def _outlived(clear_: Dict[str, Any], finding: Optional[Dict[str, Any]], now: float) -> Optional[str]:
    """Why a confirmed reading ends this clear, or ``None`` while it holds."""
    if finding is not None:
        return None if _covers(clear_, finding) else "raised again"
    event_ts = _number(clear_.get("event_ts"))
    return "over" if event_ts is None or now - event_ts > _EVENT_KEEP_S else None


def observe(reading: Dict[str, Any], now: Optional[float] = None) -> None:
    """Drop the clears a confirmed ``reading`` has outlived. Never raises for a
    file it cannot write: the next reading tries again."""
    if reading.get("verdict") not in ("ok", "watch", "act"):
        return
    findings = {f["id"]: f for f in reading.get("findings") or []}
    now = time.time() if now is None else now
    with _lock:
        clears = _read()
        ended = {k: why for k, c in clears.items() if (why := _outlived(c, findings.get(k), now))}
        if not ended:
            return
        try:
            _save({k: c for k, c in clears.items() if k not in ended})
        except OSError as exc:
            logger.warning("⚠️ cleared PC load alerts not saved: %s", exc.__class__.__name__)
            return
    for alert_id, why in ended.items():
        logger.info("ℹ️ PC load alert clear dropped: %s (%s)", alert_id, why)


def view(reading: Dict[str, Any]) -> Dict[str, Any]:
    """``reading`` as the window shows it: the verdict of what is not cleared,
    those ``alerts``, and the cleared ones ``still_over`` their limit."""
    out = {k: v for k, v in reading.items() if k != "findings"}
    findings = reading.get("findings") or []
    clears = _read() if findings else {}
    hidden = [f for f in findings if _covers(clears.get(f["id"]), f)]
    left = sorted((f for f in findings if f not in hidden), key=lambda f: -_RANK[f["level"]])
    out["alerts"] = [{k: f[k] for k in ("id", "level", "reason", "fix")}
                     for f in left if f["level"] in _CLEARABLE][:_MAX_SHOWN]
    out["still_over"] = [f["reason"] for f in hidden if f["event_ts"] is None][:_MAX_SHOWN]
    # A verdict worse than every finding has a cause no clear covers.
    explained = max((_RANK[f["level"]] for f in findings), default=0) >= _RANK[reading["verdict"]]
    if not hidden or not explained:
        return out
    verdict = left[0]["level"] if left else "ok"
    worst = [f for f in left if f["level"] == verdict]
    fixes = [f["fix"] for f in worst if f["fix"]]
    more = f" (+{len(left) - 1} more)" if len(left) > 1 else ""
    out.update(
        verdict=verdict, why="hub" if verdict == "unknown" else None,
        reason=worst[0]["reason"] + more if worst else None,
        # The hub's own preference: a restart names the process the sheet can offer.
        fix=next((f for f in fixes if f.startswith("Restart ")), fixes[0] if fixes else None),
    )
    return out

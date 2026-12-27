"""Hook-state-file IO for the Board tab (split out of ``board.py``).

Reads the three files fleet-config's hooks/statusline/workflows write:

* the **sessions-state file** (``session_state`` hook —
  ``~/.claude/hooks/state/sessions-state.json``): ``working`` / ``needs-you``
  / ``idle`` rows per recent Claude Code session.
* the **rate-limits cache** (a statusline writer): the 7d Claude usage
  percentage.
* the **active-issues file** (the shared issue workflows —
  ``~/.claude/hooks/state/active-issues.json``): issue branches currently in
  flight across the fleet.

Both share the same degradation contract: a
missing/corrupt/stale file must never error — callers get an
``available: False`` shape with empty/``None`` fields instead of an
exception, so a board render never breaks on a cold or torn state file.

Also home to the small time/parse helpers (:func:`utc_now`, :func:`parse_iso`,
:func:`iso_z`, :func:`age_seconds`) shared by :mod:`src.board.live.sessions` and
:mod:`src.board.live.transcript` — every board-side timestamp flows through these
same two tolerant parsers.
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, Optional

from src._json_io import read_text_held
from src.chief.hook_state import missing_note

logger = logging.getLogger(__name__)

# A state row (or the whole file) older than this is treated as gone-cold —
# matches the writer's own prune horizon in fleet-config's session_state hook.
STATE_STALE_AFTER = timedelta(hours=24)

# The raw stamp :mod:`src.board.live.state_reconcile` gives a row whose process is
# provably gone. The hook writer never produces it; it replaces the stamp so
# the row is history, not a session.
STATUS_ENDED = "ended"

# The rate-limits cache is meant to read as near-real-time — the
# statusline that writes it re-renders on every assistant message — so this
# is far shorter than STATE_STALE_AFTER's 24h (that one tolerates a cold
# session; a usage percentage sitting stale for hours would be misleading).
RATE_LIMITS_STALE_AFTER = timedelta(minutes=10)


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def parse_iso(raw: Any) -> Optional[datetime]:
    """Tolerant ISO-8601 parse; naive stamps are assumed local (job records)."""
    if not isinstance(raw, str) or not raw:
        return None
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.astimezone()
    return parsed


def parse_utc_iso(raw: Any) -> Optional[datetime]:
    """Tolerant ISO-8601 parse that always returns an aware value, or ``None``.

    A naive stamp is read as UTC, so a comparison against an aware ``now`` can
    never raise. :func:`parse_iso` is the variant for the stamps that are
    local time on purpose (job records).
    """
    if not isinstance(raw, str) or not raw:
        return None
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def iso_z(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def age_seconds(anchor: Optional[datetime], now: datetime) -> Optional[int]:
    if anchor is None:
        return None
    return max(0, int((now - anchor).total_seconds()))


def _unavailable(empty: Dict[str, Any], path: Path) -> Dict[str, Any]:
    """``empty`` plus the needs-fleet-config note when the file or its folder is absent."""
    note = missing_note(path)
    return {**empty, "note": note} if note else empty


def read_sessions_state(path: Path, *, now: Optional[datetime] = None) -> Dict[str, Any]:
    """Read the hook-written state file with full staleness tolerance.

    Absent / unreadable / corrupt → ``{"available": False, ...}`` with empty
    rows (precedent: ``life_os.recap_status`` and ``jobs._read_queue_file``).
    ``stale`` is true when the newest row is older than
    :data:`STATE_STALE_AFTER` — the hooks have stopped writing.

    ``rows`` is the hot set every Board, session-list and transcript build
    walks: a row stamped :data:`STATUS_ENDED` is not in it. Those rows stay
    readable as history under ``ended_rows`` (the chief's exit evidence reads
    them there).
    """
    now = now or utc_now()
    empty: Dict[str, Any] = {
        "available": False, "stale": False, "updated_at": None, "rows": {}, "ended_rows": {},
    }
    try:
        data = json.loads(read_text_held(path))
    except (OSError, ValueError):
        return _unavailable(empty, path)
    if not isinstance(data, dict):
        return empty

    all_rows = {
        str(sid): row for sid, row in data.items() if isinstance(row, dict)
    }
    stamps = [
        stamp
        for stamp in (parse_iso(row.get("updated_at")) for row in all_rows.values())
        if stamp is not None
    ]
    newest = max(stamps) if stamps else None
    return {
        "available": True,
        "stale": bool(newest is not None and now - newest > STATE_STALE_AFTER),
        "updated_at": iso_z(newest) if newest else None,
        "rows": {sid: row for sid, row in all_rows.items() if row.get("status") != STATUS_ENDED},
        "ended_rows": {sid: row for sid, row in all_rows.items() if row.get("status") == STATUS_ENDED},
    }


def read_active_issues(path: Path, *, now: Optional[datetime] = None) -> Dict[str, Any]:
    """Read fresh cross-repo issue markers with tolerant degradation.

    Fleet-config's issue workflows key rows by ``<repo>#<number>`` and stamp
    ``started_at`` once the branch is ready. Missing/corrupt input is
    unavailable; malformed and older-than-24h rows are omitted individually so
    an abandoned workflow can never disable a backlog card forever.
    """
    now = now or utc_now()
    empty: Dict[str, Any] = {"available": False, "updated_at": None, "rows": {}}
    try:
        data = json.loads(read_text_held(path, encoding="utf-8-sig"))
    except (OSError, ValueError):
        return _unavailable(empty, path)
    if not isinstance(data, dict):
        return empty

    cutoff = now - STATE_STALE_AFTER
    rows: Dict[str, Any] = {}
    stamps = []
    for row in data.values():
        if not isinstance(row, dict):
            continue
        repo = row.get("repo")
        number = row.get("number")
        started_at = parse_iso(row.get("started_at"))
        if (
            not isinstance(repo, str)
            or not repo.strip()
            or not isinstance(number, int)
            or isinstance(number, bool)
            or number <= 0
            or started_at is None
            or started_at < cutoff
        ):
            continue
        rows[f"{repo.strip().lower()}#{number}"] = row
        stamps.append(started_at)

    newest = max(stamps) if stamps else None
    return {
        "available": True,
        "updated_at": iso_z(newest) if newest else None,
        "rows": rows,
    }


def _rate_limit_window(raw: Any) -> Optional[Dict[str, Any]]:
    """One ``seven_day`` window, tolerant field-by-field.

    ``raw`` may be absent, ``null``, or a dict with either sub-field missing
    or ``null`` — a future writer may report a window before it has learned
    ``resets_at``, say. Any shape short of "a dict" collapses to ``None``
    (window not reported); within a dict, each sub-field is pulled
    independently so one bad field doesn't blank the other.
    """
    if not isinstance(raw, dict):
        return None
    pct = raw.get("used_percentage")
    used_percentage = pct if isinstance(pct, (int, float)) else None
    resets_at: Optional[int] = None
    raw_resets = raw.get("resets_at")
    if isinstance(raw_resets, (int, float)):
        resets_at = int(raw_resets)
    return {"used_percentage": used_percentage, "resets_at": resets_at}


def read_rate_limits(path: Path, *, now: Optional[datetime] = None) -> Dict[str, Any]:
    """The cached 7d Claude usage percentage a statusline writer maintains.

    Mirrors :func:`read_sessions_state`'s degradation contract exactly:
    absent/corrupt/non-dict file → ``available: False`` with the window
    ``None``, never an error. ``stale`` is driven by the file's own
    ``captured_at`` stamp (when the writer last ran) against
    :data:`RATE_LIMITS_STALE_AFTER` — *not* by either window's ``resets_at``,
    which is the reset moment, not a freshness signal.
    """
    now = now or utc_now()
    empty: Dict[str, Any] = {
        "available": False,
        "stale": False,
        "updated_at": None,
        "seven_day": None,
    }
    try:
        # utf-8-sig: the statusline writer is an external PowerShell script
        # we don't fully control, and .NET's UTF8Encoding can default to
        # emitting a BOM — utf-8-sig strips one if present and reads plain
        # utf-8 identically otherwise, so a BOM never masquerades as a
        # corrupt file.
        data = json.loads(read_text_held(path, encoding="utf-8-sig"))
    except (OSError, ValueError):
        return _unavailable(empty, path)
    if not isinstance(data, dict):
        return empty

    captured_at = parse_iso(data.get("captured_at"))
    return {
        "available": True,
        "stale": bool(
            captured_at is not None and now - captured_at > RATE_LIMITS_STALE_AFTER
        ),
        "updated_at": iso_z(captured_at) if captured_at else None,
        "seven_day": _rate_limit_window(data.get("seven_day")),
    }

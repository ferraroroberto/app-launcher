"""Origins beside the vendored usage log, in the same ``usage.sqlite3``.

``src/usage_log.py`` is vendored and has no origin column, so this keeps two
launcher-side tables next to its ``events``:

- ``event_origins``: one origin per event id, written by a trigger on the
  same connection as the insert, so a stored event and its origin commit
  together. An event with no row here (written before origins, or by another
  writer) reads as ``unknown``. A second trigger drops the row with its event.
- ``session_opens``: one row per session the launcher spawned (when, who, on
  which device class). A launch is no page event, so it has no ``events`` row.

Reads go through :func:`open_scoped`, where ``events`` holds only one scope's
rows, so the vendored summary and foreground-time queries count that scope
without knowing about origins. The privacy contract is the log's own: every
value is a closed constant or a timestamp.
"""

from __future__ import annotations

import logging
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional, Tuple

from src.usage.origin import ORIGINS, SCOPES, UNKNOWN
from src.usage_log import DEFAULT_MAX_AGE_DAYS, UsageLog, format_ts, open_read_only

logger = logging.getLogger(__name__)

_COMPANION_SCHEMA = """
CREATE TABLE IF NOT EXISTS event_origins (
    event_id INTEGER PRIMARY KEY,
    origin   TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS session_opens (
    id           INTEGER PRIMARY KEY,
    ts           TEXT NOT NULL,
    origin       TEXT NOT NULL,
    device_class TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS session_opens_ts ON session_opens (ts);
CREATE TRIGGER IF NOT EXISTS event_origins_prune AFTER DELETE ON events
BEGIN
    DELETE FROM event_origins WHERE event_id = OLD.id;
END;
"""


class OriginUsageLog(UsageLog):
    """The vendored log, stamping every row it inserts with one origin."""

    def __init__(self, db_path: Path, origin: str = UNKNOWN) -> None:
        if origin not in ORIGINS:
            raise ValueError(f"unknown origin: {origin}")
        super().__init__(db_path)
        self.origin = origin

    def _connect(self) -> sqlite3.Connection:
        conn = super()._connect()
        conn.executescript(_COMPANION_SCHEMA)
        conn.create_function("this_origin", 0, lambda: self.origin)
        # TEMP: it tags this connection's inserts only. OR REPLACE: a row id
        # freed by pruning can come back.
        conn.execute(
            "CREATE TEMP TRIGGER tag_origin AFTER INSERT ON main.events BEGIN"
            " INSERT OR REPLACE INTO event_origins (event_id, origin)"
            " VALUES (NEW.id, this_origin()); END"
        )
        return conn

    def record_session_open(self, device_class: str, *, now: Optional[datetime] = None) -> None:
        """One spawned session, and the same age limit the events have."""
        moment = now or datetime.now(timezone.utc)
        conn = self._connect()
        try:
            with conn:
                conn.execute(
                    "INSERT INTO session_opens (ts, origin, device_class) VALUES (?, ?, ?)",
                    (format_ts(moment), self.origin, device_class),
                )
                conn.execute(
                    "DELETE FROM session_opens WHERE ts < ?",
                    (format_ts(moment - timedelta(days=DEFAULT_MAX_AGE_DAYS)),),
                )
        finally:
            conn.close()


def record_session_open(db_path: Path, origin: str, device_class: str) -> None:
    """Count one session open. Never raises: counting must not fail a launch."""
    try:
        OriginUsageLog(db_path, origin).record_session_open(device_class)
    except (sqlite3.Error, OSError) as exc:
        logger.info("ℹ️ usage log: session open not counted (%s)", exc)


def has_table(conn: sqlite3.Connection, name: str) -> bool:
    """Whether the file has the table; one written before origins has neither."""
    found = conn.execute(
        "SELECT 1 FROM main.sqlite_master WHERE type = 'table' AND name = ?", (name,)
    ).fetchone()
    return found is not None


def open_scoped(db_path: Path, scope: str) -> sqlite3.Connection:
    """:func:`open_origins` for one scope's origins."""
    return open_origins(db_path, SCOPES[scope])


def open_origins(db_path: Path, wanted: Tuple[str, ...]) -> sqlite3.Connection:
    """A read-only connection whose ``events`` are only rows of ``wanted``
    origins; a row with no stored origin counts as ``unknown``.

    Raises ``FileNotFoundError`` when there is no log, as the vendored opener
    does. The temp view shadows ``main.events`` for unqualified names.
    """
    conn = open_read_only(db_path)
    try:
        conn.create_function("in_scope", 1, lambda origin: (origin or UNKNOWN) in wanted)
        if has_table(conn, "event_origins"):
            conn.execute(
                "CREATE TEMP VIEW events AS SELECT e.* FROM main.events AS e"
                " LEFT JOIN main.event_origins AS o ON o.event_id = e.id"
                " WHERE in_scope(o.origin)"
            )
        else:
            conn.execute(
                "CREATE TEMP VIEW events AS SELECT * FROM main.events WHERE in_scope(NULL)"
            )
    except sqlite3.Error:
        conn.close()
        raise
    return conn

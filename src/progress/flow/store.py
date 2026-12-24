"""The per-issue event store: SQLite in the app's runtime-data folder.

Every time is UTC text (``2026-12-24T17:01:56Z``), so rows sort and compare as
text. ``sources`` holds how each source's last read went; a source with no row
was never read, which a reader shows as unknown and never as zero.
"""

from __future__ import annotations

import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

from src import runtime_files
from src.runtime_data import runtime_db_path

DB_FILE = "coding-flow.sqlite3"

OK = "ok"
STALE = "stale"
UNKNOWN = "unknown"

LANE_LOG = "lane_log"
CHIEF_MAP = "chief_map"
LANE_EVENTS = "lane_events"
GITHUB_PREFIX = "github:"

_SCHEMA = """
CREATE TABLE IF NOT EXISTS issues (
  repo TEXT NOT NULL, number INTEGER NOT NULL, title TEXT NOT NULL, url TEXT NOT NULL,
  created_at TEXT NOT NULL,
  closed_at TEXT, reason TEXT, pr INTEGER, merged_at TEXT, PRIMARY KEY (repo, number));
CREATE TABLE IF NOT EXISTS merges (
  repo TEXT NOT NULL, number INTEGER NOT NULL, merged_at TEXT NOT NULL, PRIMARY KEY (repo, number));
CREATE TABLE IF NOT EXISTS lanes (
  lane_key TEXT PRIMARY KEY, source TEXT NOT NULL, repo TEXT NOT NULL, issue INTEGER NOT NULL,
  started_at TEXT NOT NULL, ended_at TEXT, agent TEXT, model TEXT, gate_reds INTEGER, steers INTEGER,
  listed INTEGER NOT NULL DEFAULT 1);
CREATE TABLE IF NOT EXISTS lane_events (
  ts TEXT NOT NULL, kind TEXT NOT NULL, subject TEXT NOT NULL, label TEXT NOT NULL, exit INTEGER,
  PRIMARY KEY (ts, kind, subject, label));
CREATE TABLE IF NOT EXISTS sources (
  name TEXT PRIMARY KEY, state TEXT NOT NULL, reason TEXT, read_at TEXT, tried_at TEXT NOT NULL);
"""

_READS = {
    "issues": "SELECT * FROM issues",
    "merges": "SELECT * FROM merges",
    "lanes": "SELECT * FROM lanes",
    "lane_events": "SELECT * FROM lane_events",
    "sources": "SELECT * FROM sources",
}


def db_path() -> Path:
    """The store's file; the folder is created."""
    return runtime_db_path("app-launcher", DB_FILE, create=True)


def stamp(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse(text: str) -> datetime:
    return datetime.fromisoformat(text.replace("Z", "+00:00"))


def connect(path: Path) -> sqlite3.Connection:
    """A writer's connection, with the tables in place."""
    conn = runtime_files.connect_sqlite(path, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.executescript(_SCHEMA)
    return conn


def save_repo(conn: sqlite3.Connection, repo: str, raw: Dict[str, Any], now: str) -> None:
    """Fold one repo's read into the store and mark it read, in one transaction."""
    with conn:
        conn.executemany(
            "INSERT OR REPLACE INTO issues VALUES "
            "(:repo, :number, :title, :url, :created_at, :closed_at, :reason, :pr, :merged_at)",
            [{"repo": repo, **issue} for issue in raw["issues"]],
        )
        conn.executemany(
            "INSERT OR REPLACE INTO merges VALUES (:repo, :number, :merged_at)",
            [{"repo": repo, **merge} for merge in raw["merges"]],
        )
        mark(conn, GITHUB_PREFIX + repo, now, None)


def save_lanes(conn: sqlite3.Connection, source: str, rows: Iterable[Dict[str, Any]], now: str) -> None:
    """Keep every lane ever seen in ``source``; ``listed`` says which its file still names."""
    with conn:
        conn.execute("UPDATE lanes SET listed = 0 WHERE source = ?", (source,))
        conn.executemany(
            "INSERT OR REPLACE INTO lanes VALUES "
            "(:lane_key, :source, :repo, :issue, :started_at, :ended_at, :agent, :model, :gate_reds, :steers, 1)",
            [{"source": source, **row} for row in rows],
        )
        mark(conn, source, now, None)


def save_events(conn: sqlite3.Connection, rows: Iterable[Dict[str, Any]], now: str) -> None:
    with conn:
        conn.executemany(
            "INSERT OR IGNORE INTO lane_events VALUES (:ts, :kind, :subject, :label, :exit)", list(rows))
        mark(conn, LANE_EVENTS, now, None)


def save_failure(conn: sqlite3.Connection, source: str, reason: str, now: str) -> None:
    """The read failed: ``stale`` when an earlier one is kept, else ``unknown``."""
    with conn:
        mark(conn, source, now, reason)


def mark(conn: sqlite3.Connection, name: str, now: str, reason: Optional[str]) -> None:
    """Record how a read of ``name`` went; ``reason`` is None when it worked."""
    before = conn.execute("SELECT read_at FROM sources WHERE name = ?", (name,)).fetchone()
    read_at = now if reason is None else (before["read_at"] if before else None)
    state = OK if reason is None else (STALE if read_at else UNKNOWN)
    conn.execute("INSERT OR REPLACE INTO sources VALUES (?, ?, ?, ?, ?)", (name, state, reason, read_at, now))


def repo_read_at(conn: sqlite3.Connection, repo: str) -> Optional[str]:
    row = conn.execute("SELECT read_at FROM sources WHERE name = ?", (GITHUB_PREFIX + repo,)).fetchone()
    return row["read_at"] if row else None


def load(path: Path) -> Dict[str, List[Dict[str, Any]]]:
    """Every table as plain rows, read-only; no file yet is empty tables."""
    if not path.is_file():
        return {table: [] for table in _READS}
    with closing(runtime_files.connect_sqlite_read_only(path)) as conn:
        conn.row_factory = sqlite3.Row
        return {table: [dict(row) for row in conn.execute(sql)] for table, sql in _READS.items()}

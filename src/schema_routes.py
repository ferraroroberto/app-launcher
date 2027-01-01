"""``GET /api/schema``: the structure of the app's SQLite files, read live.

The server half of ``app/webapp/static/_vendored/data/data-structure/``. The app
declares each database in code or from its own config, with the label its
Settings row shows:

    from src.runtime_data import runtime_db_path
    from src.schema_routes import SchemaDatabase, schema_router

    app.include_router(schema_router(
        [SchemaDatabase(id="usage", label="Usage log",
                        path=runtime_db_path("my-app", "usage.sqlite3"))],
        guard=require_auth,   # the dependency the app's other private routes use
    ))

**Structure only.** A reply holds table, view, column and index names, declared
types and the links between tables. No row is ever selected, and nothing that
can carry a value from one is sent: no default, no CHECK, no view or index SQL,
no file path and no error text. The ``sql`` column of ``sqlite_master`` is never read.

**Nothing is written.** A file is opened ``mode=ro``. That alone is not enough
for a WAL database no process has open: SQLite would create its ``-wal`` and
``-shm`` beside it. Such a file is complete without them, so it is opened
``immutable=1`` and read again if a writer arrived meanwhile. A ``-wal`` with no
``-shm`` needs a recovery, which writes, so it is never opened. A writer opening
or closing shows the same pair for an instant, so it is looked at a few times
before it is reported.

**Unknown is its own state.** A missing, unreadable, busy or half-recovered file
answers ``state: "unknown"`` with a reason, never a database with no tables.

**A link is declared or inferred, and says which.** Declared links are the
file's foreign keys. Inferred ones are guessed from a column named
``<table>_id``, only where one table answers to that name, its key is a single
column and the two declared types agree.

**Auth belongs to the app.** ``guard`` is required, so the route cannot be
mounted open by leaving it out.

Vendor-verbatim: adopters copy this file byte-identical into their own ``src/``
(manifest key ``schema_routes``). Stdlib-only at import; FastAPI is imported
only inside :func:`schema_router`.
"""

# No ``from __future__ import annotations``: FastAPI reads the handler's
# annotations at runtime, and ``Response`` is imported inside the factory.
# Python 3.9 stays supported: ``Optional[X]``, no ``zip(strict=)``.
import logging
import sqlite3
import time
from collections.abc import Callable, Sequence
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Optional

if TYPE_CHECKING:
    from fastapi import APIRouter

logger = logging.getLogger(__name__)

#: Why a file's structure is unknown. The page has its own words for each.
MISSING = "missing"
NOT_A_DATABASE = "not-a-database"
BUSY = "busy"
NEEDS_RECOVERY = "needs-recovery"
UNREADABLE = "unreadable"

_MAGIC = b"SQLite format 3\x00"
#: How long a read waits for a writer before it answers "busy".
_TIMEOUT_SECONDS = 1.0
#: Reads of a file a writer changed meanwhile, before it answers "busy".
_ATTEMPTS = 3
#: Reads of a -wal without its -shm, this far apart, before it answers "needs-recovery".
_RECOVERY_READS = 5
_RECOVERY_PAUSE_SECONDS = 0.02


@dataclass(frozen=True)
class SchemaDatabase:
    """One SQLite file the app shows, with the label its row carries."""

    id: str
    label: str
    path: Path


class SchemaUnknown(Exception):
    """The structure could not be read; ``reason`` is one of the constants above."""

    def __init__(self, reason: str, detail: str = "") -> None:
        super().__init__(detail or reason)
        self.reason = reason


def _sidecar(path: Path, suffix: str) -> Path:
    return path.with_name(path.name + suffix)


def _fingerprint(path: Path) -> tuple[int, int, bool]:
    stat = path.stat()
    return stat.st_mtime_ns, stat.st_size, _sidecar(path, "-wal").exists()


def _open_uri(path: Path) -> str:
    """The URI that reads *path* as it is now without creating a file beside it."""
    with path.open("rb") as handle:
        header = handle.read(20)
    if header and not header.startswith(_MAGIC):
        raise SchemaUnknown(NOT_A_DATABASE)
    uri = path.resolve().as_uri() + "?mode=ro"
    is_wal = len(header) == 20 and header[18] == 2
    if is_wal and not _sidecar(path, "-wal").exists():
        return uri + "&immutable=1"
    if is_wal and not _sidecar(path, "-shm").exists():
        raise SchemaUnknown(NEEDS_RECOVERY)
    return uri


def _is_busy(exc: Exception) -> bool:
    return isinstance(exc, sqlite3.OperationalError) and any(word in str(exc) for word in ("locked", "busy"))


def _failure(exc: Exception) -> SchemaUnknown:
    if isinstance(exc, FileNotFoundError):
        return SchemaUnknown(MISSING)
    if _is_busy(exc):
        return SchemaUnknown(BUSY, str(exc))
    return SchemaUnknown(UNREADABLE, f"{type(exc).__name__}: {exc}")


def read_schema(path: Path) -> dict[str, Any]:
    """The tables and links of the SQLite file at *path*; raises :class:`SchemaUnknown`."""
    # While its writer opens or closes it, a healthy WAL database has for an instant
    # a -wal without its -shm. One a crash left half-recovered keeps giving that answer.
    for _ in range(_RECOVERY_READS - 1):
        try:
            return _read_settled(path)
        except SchemaUnknown as exc:
            if exc.reason != NEEDS_RECOVERY:
                raise
        time.sleep(_RECOVERY_PAUSE_SECONDS)
    return _read_settled(path)


def _read_settled(path: Path) -> dict[str, Any]:
    """One answer about *path*, read again while a writer changes it underneath."""
    try:
        for _ in range(_ATTEMPTS):
            before = _fingerprint(path)
            uri = _open_uri(path)
            # runtime-write-exempt: a read-only URI onto a file the app already owns
            with closing(sqlite3.connect(uri, uri=True, timeout=_TIMEOUT_SECONDS)) as conn:
                conn.execute("PRAGMA query_only=ON")
                found = _collect(conn)
            # `immutable` takes no lock, so a writer that arrived is noticed here.
            if "&immutable=1" not in uri or _fingerprint(path) == before:
                return found
    except (OSError, sqlite3.Error) as exc:
        raise _failure(exc) from exc
    raise SchemaUnknown(BUSY, "the file kept changing while it was read")


def _collect(conn: sqlite3.Connection) -> dict[str, Any]:
    conn.text_factory = lambda raw: raw.decode("utf-8", "replace")
    # One transaction, so every table is read from the same moment.
    conn.execute("BEGIN")
    master = conn.execute(
        "SELECT type, name, rootpage FROM sqlite_master "
        "WHERE type IN ('table', 'view') AND substr(name, 1, 7) <> 'sqlite_' "
        "ORDER BY name COLLATE NOCASE"
    ).fetchall()
    shadows = _shadow_tables(conn)
    tables = [
        _table(conn, name, "view" if kind == "view" else "table" if rootpage else "virtual")
        for kind, name, rootpage in master
        if name not in shadows
    ]
    by_name = {table["name"].lower(): table for table in tables if table["kind"] != "view"}
    links = [link for table in by_name.values() for link in _declared_links(conn, table, by_name)]
    links += _inferred_links(by_name, links)
    return {"tables": tables, "links": links}


def _shadow_tables(conn: sqlite3.Connection) -> set[str]:
    """A virtual table's internal storage tables; SQLite before 3.37 cannot name them."""
    try:
        rows = conn.execute("SELECT name FROM pragma_table_list WHERE type = 'shadow'").fetchall()
    except sqlite3.OperationalError as exc:
        if _is_busy(exc):
            raise
        return set()
    return {row[0] for row in rows}


def _table(conn: sqlite3.Connection, name: str, kind: str) -> dict[str, Any]:
    columns: Optional[list[dict[str, Any]]] = None
    indexes: list[dict[str, Any]] = []
    try:
        rows = conn.execute(
            'SELECT name, type, "notnull", pk, hidden FROM pragma_table_xinfo(?) ORDER BY cid', (name,)
        ).fetchall()
        columns = [
            {
                "name": column,
                "type": declared or "",
                "pk": pk,
                "not_null": bool(not_null),
                "generated": hidden in (2, 3),
            }
            for column, declared, not_null, pk, hidden in rows
            if hidden != 1
        ]
        indexes = _indexes(conn, name)
    except sqlite3.OperationalError as exc:
        if _is_busy(exc):
            raise
        # A broken view, or a virtual table whose module this Python lacks: the
        # table exists and its columns are unknown.
        logger.info("ℹ️ the columns of %s could not be read: %s", name, exc)
        columns = None
    return {"name": name, "kind": kind, "columns": columns or None, "indexes": indexes}


def _indexes(conn: sqlite3.Connection, table: str) -> list[dict[str, Any]]:
    rows = conn.execute(
        'SELECT name, "unique", origin, partial FROM pragma_index_list(?) ORDER BY seq', (table,)
    ).fetchall()
    return [
        {
            "name": name,
            "unique": bool(unique),
            # c = CREATE INDEX, u = a UNIQUE constraint, pk = the primary key.
            "origin": origin,
            "partial": bool(partial),
            # None is an expression or the rowid: not a column, and its text may hold a value.
            "columns": [
                row[0] for row in conn.execute("SELECT name FROM pragma_index_info(?) ORDER BY seqno", (name,))
            ],
        }
        for name, unique, origin, partial in rows
    ]


def _key_columns(table: dict[str, Any]) -> list[str]:
    keyed = [column for column in table["columns"] or () if column["pk"]]
    return [column["name"] for column in sorted(keyed, key=lambda column: column["pk"])]


def _link(
    child: dict[str, Any], columns: list[str], parent: str, parent_columns: list[str], kind: str, *, known: bool
) -> dict[str, Any]:
    wanted = {column.lower() for column in columns}
    used = [column for column in child["columns"] or () if column["name"].lower() in wanted]
    uniques = [_key_columns(child)] + [
        index["columns"] for index in child["indexes"] if index["unique"] and not index["partial"]
    ]
    return {
        "from": child["name"],
        "columns": columns,
        "to": parent,
        "to_columns": parent_columns,
        "kind": kind,
        # At most one child per parent: the columns are a whole key of the child.
        "one": any({str(name).lower() for name in unique} == wanted for unique in uniques if unique),
        # A child may have no parent.
        "optional": not used or any(not column["not_null"] and not column["pk"] for column in used),
        # False when the file names a table it does not hold.
        "known": known,
    }


def _declared_links(
    conn: sqlite3.Connection, child: dict[str, Any], by_name: dict[str, dict[str, Any]]
) -> list[dict[str, Any]]:
    if child["columns"] is None:
        return []
    rows = conn.execute(
        'SELECT id, "table", "from", "to" FROM pragma_foreign_key_list(?) ORDER BY id DESC, seq', (child["name"],)
    ).fetchall()
    grouped: dict[int, list[Any]] = {}
    for key_id, parent_name, column, target in rows:
        grouped.setdefault(key_id, []).append((parent_name, column, target))
    links = []
    for parts in grouped.values():
        parent = by_name.get(parts[0][0].lower())
        targets = [target for _, _, target in parts]
        # A foreign key that names no column points at the parent's primary key.
        if None in targets:
            targets = _key_columns(parent) if parent else []
        links.append(_link(
            child, [column for _, column, _ in parts], parent["name"] if parent else parts[0][0],
            targets, "declared", known=parent is not None,
        ))
    return links


def _singulars(name: str) -> set[str]:
    """The names a ``<name>_id`` column may use for a table called *name*."""
    found = {name}
    if name.endswith("ies"):
        found.add(name[:-3] + "y")
    if name.endswith("es"):
        found.add(name[:-2])
    if name.endswith("s") and not name.endswith("ss"):
        found.add(name[:-1])
    return found


def _affinity(declared: str) -> str:
    """SQLite's type affinity, or "" when no type is declared (agrees with any)."""
    text = declared.upper()
    if not text:
        return ""
    for affinity, marks in (("int", ("INT",)), ("text", ("CHAR", "CLOB", "TEXT")), ("blob", ("BLOB",)),
                            ("real", ("REAL", "FLOA", "DOUB"))):
        if any(mark in text for mark in marks):
            return affinity
    return "numeric"


def _table_called(
    base: str, child: dict[str, Any], by_name: dict[str, dict[str, Any]]
) -> Optional[dict[str, Any]]:
    """The one other table *base* names; the exact name wins, two plurals are no answer."""
    exact = by_name.get(base)
    matches = [exact] if exact else [table for name, table in by_name.items() if base in _singulars(name)]
    return matches[0] if len(matches) == 1 and matches[0] is not child else None


def _inferred_links(by_name: dict[str, dict[str, Any]], declared: list[dict[str, Any]]) -> list[dict[str, Any]]:
    taken = {(link["from"], column.lower()) for link in declared for column in link["columns"]}
    links = []
    for child in by_name.values():
        for column in child["columns"] or ():
            lowered = column["name"].lower()
            if not lowered.endswith("_id") or (child["name"], lowered) in taken:
                continue
            parent = _table_called(lowered[:-3], child, by_name)
            key = _key_columns(parent) if parent else []
            if parent is None or len(key) != 1:
                continue
            key_type = next(entry["type"] for entry in parent["columns"] if entry["name"] == key[0])
            types = {_affinity(column["type"]), _affinity(key_type)} - {""}
            if len(types) <= 1:
                links.append(_link(child, [column["name"]], parent["name"], key, "inferred", known=True))
    return links


def database_payload(database: SchemaDatabase) -> dict[str, Any]:
    """One database as the page reads it: its structure, or ``unknown`` and why."""
    payload: dict[str, Any] = {"id": database.id, "label": database.label}
    try:
        return {**payload, "state": "ok", "reason": None, **read_schema(database.path)}
    except SchemaUnknown as exc:
        logger.warning("⚠️ the structure of database %s is unknown (%s): %s", database.id, exc.reason, exc)
        return {**payload, "state": "unknown", "reason": exc.reason, "tables": None, "links": None}


def schema_router(databases: Sequence[SchemaDatabase], *, guard: Callable[..., Any]) -> "APIRouter":
    """A router serving ``GET /api/schema`` behind ``guard``."""
    from fastapi import APIRouter, Depends, Response

    declared = tuple(databases)
    ids = [database.id for database in declared]
    if not declared or len(set(ids)) != len(ids):
        raise ValueError("declare at least one database, each with its own id")
    router = APIRouter(dependencies=[Depends(guard)])

    # A plain `def`: the read blocks on the disk, so it runs off the event loop.
    @router.get("/api/schema")
    def schema(response: Response) -> dict[str, Any]:
        response.headers["Cache-Control"] = "no-store"
        return {"databases": [database_payload(database) for database in declared]}

    return router

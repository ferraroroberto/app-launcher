"""Settings > Data structure: which of this app's SQLite files are shown.

``webapp_config.json``'s ``data_structure`` lists ``{id, label, file}`` rows.
``file`` is one bare name inside this app's runtime-data folder, so a row can
never point the reader at another program's file. A row that fails is dropped
with a warning; the rest still load. The reading is the vendored
``src/schema_routes.py``'s. Logic layer: no UI imports.
"""

from __future__ import annotations

import logging
import re
from typing import Any, Iterable, List, Optional

from src.runtime_data import runtime_data_dir
from src.schema_routes import SchemaDatabase

logger = logging.getLogger(__name__)

APP = "app-launcher"

# The launcher's own databases, shown until the config lists others.
DEFAULT_ROWS = (
    {"id": "jobs", "label": "Job runs", "file": "_index.sqlite"},
    {"id": "usage", "label": "Usage log", "file": "usage.sqlite3"},
    {"id": "timings", "label": "Load timings", "file": "perf.sqlite3"},
    {"id": "coding-flow", "label": "Coding flow", "file": "coding-flow.sqlite3"},
)

_ID_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,63}")
# One bare file name: no separator, no drive, no leading dot.
_FILE_RE = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,99}")
_MAX_LABEL = 60


def _problem(row: Any, taken: set[str]) -> Optional[str]:
    if not isinstance(row, dict):
        return "not an object"
    values = [row.get(key) for key in ("id", "label", "file")]
    if not all(isinstance(value, str) for value in values):
        return "id, label and file must be text"
    if not _ID_RE.fullmatch(row["id"]):
        return "id must be a short lowercase slug"
    if row["id"] in taken:
        return "id is used twice"
    if not row["label"].strip() or len(row["label"]) > _MAX_LABEL:
        return "label is empty or too long"
    if not _FILE_RE.fullmatch(row["file"]):
        return "file must be a bare file name"
    return None


def default_rows() -> List[dict]:
    """A fresh copy of :data:`DEFAULT_ROWS`, for the config field."""
    return [dict(row) for row in DEFAULT_ROWS]


def parse_databases(rows: Iterable[Any]) -> List[SchemaDatabase]:
    """The valid rows, in order, each resolved under the runtime-data folder."""
    found: List[SchemaDatabase] = []
    taken: set[str] = set()
    folder = runtime_data_dir(APP)
    for index, row in enumerate(rows):
        problem = _problem(row, taken)
        if problem:
            logger.warning("⚠️  data_structure[%d] dropped: %s", index, problem)
            continue
        taken.add(row["id"])
        found.append(SchemaDatabase(row["id"], row["label"].strip(), folder / row["file"]))
    return found

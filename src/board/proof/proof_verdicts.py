"""The proof judge's verdicts, one per merged UI PR, in the launcher's runtime data.

:mod:`src.board.proof.proof_judge` writes one verdict per ``repo#PR`` after it read
that PR's stored proof report against the issue's acceptance criteria. The
report store (``<repo>/.proof``) stays read-only: verdicts live here, in
``<runtime data>/board-proof-verdicts.json``, atomically replaced.

A verdict's ``state`` is one of:

* ``ok``: every criterion met and no doubt;
* ``doubt``: the judge raised at least one doubt, quoted in ``doubts``. The
  owner answers them on the Done card: "Looks fine" sets ``accepted_at``, and
  "File a fix" sets ``filed`` (``{ref, url, at}``) once the issue is filed.
  Either is an outcome for every doubt on the row, so a handled row leaves
  the Board (:func:`attach`) and does not come back;
* ``not_judged``: the judge could not run or could not read what it needed;
  ``reason`` says which. Never shown as a pass. It is tried again after
  :data:`RETRY_AFTER_S`, at most :data:`MAX_ATTEMPTS` times in all.

The Board also shows ``doubt-unresolved``, never stored here: a ``doubt`` the
lane merged over (:func:`src.board.proof.proof_judge.annotate`).

The Board's poll reads the file through one ``stat`` while it is unchanged.
A missing or corrupt file reads as no verdicts; a failed write raises
:class:`OSError` to the caller.
"""

from __future__ import annotations

import logging
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from src import runtime_files
from src._json_io import atomic_write_json, read_json_or
from src.runtime_data import runtime_data_dir

logger = logging.getLogger(__name__)

FILE_NAME = "board-proof-verdicts.json"
# Set by tests (tests/conftest.py); ``None`` is the runtime-data file.
STORE_FILE: Optional[Path] = None

OK = "ok"
DOUBT = "doubt"
NOT_JUDGED = "not_judged"
STATES = (OK, DOUBT, NOT_JUDGED)
# Shown, not stored; fleet-config's name for it.
DOUBT_UNRESOLVED = "doubt-unresolved"

# A hub that was down or a gh call that failed is worth another try, but a
# report the judge cannot read stays unreadable, so the tries are capped.
RETRY_AFTER_S = 3600.0
MAX_ATTEMPTS = 3

# What the Board shows of a verdict; ``attempts`` and the stamps stay server-side.
_PUBLIC = (
    "state", "reason", "summary", "doubts", "criteria_met", "criteria_total",
    "shots", "matrix", "gate", "additions", "deletions", "accepted_at", "filed", "issue",
)

_lock = threading.Lock()
_cache: Dict[str, Tuple[Tuple[int, int], Dict[str, Any]]] = {}


def store_path() -> Path:
    """Where the verdicts live, resolved per call."""
    return STORE_FILE or runtime_data_dir("app-launcher") / FILE_NAME


def key(repo: str, pr: int) -> str:
    return f"{repo}#{pr}"


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def read_all(path: Optional[Path] = None) -> Dict[str, Any]:
    """Every verdict by key, re-read only when the file's size or mtime moved."""
    target = path or store_path()
    try:
        stat = target.stat()
    except OSError:
        return {}
    sig = (stat.st_size, stat.st_mtime_ns)
    with _lock:
        cached = _cache.get(str(target))
        if cached is not None and cached[0] == sig:
            return cached[1]
    rows = read_json_or(target, None, "proof verdicts", expect=dict)
    if rows is None:
        # Not cached: the file's signature is unchanged once it reads again.
        return {}
    with _lock:
        _cache[str(target)] = (sig, rows)
    return rows


def get(repo: str, pr: int, path: Optional[Path] = None) -> Optional[Dict[str, Any]]:
    row = read_all(path).get(key(repo, pr))
    return row if isinstance(row, dict) else None


def is_due(row: Optional[Dict[str, Any]], now: Optional[float] = None) -> bool:
    """Whether a PR needs judging: no verdict yet, or a ``not_judged`` one due a retry."""
    if row is None:
        return True
    if row.get("state") != NOT_JUDGED:
        return False
    attempts = row.get("attempts") if isinstance(row.get("attempts"), int) else MAX_ATTEMPTS
    last = row.get("judged_ts") if isinstance(row.get("judged_ts"), (int, float)) else 0.0
    return attempts < MAX_ATTEMPTS and (now if now is not None else time.time()) - last >= RETRY_AFTER_S


def _write(mutate: Any, path: Optional[Path]) -> None:
    target = path or store_path()
    with _lock:
        rows = read_json_or(target, {}, "proof verdicts", expect=dict)
        mutate(rows)
        runtime_files.make_dirs(target.parent)
        atomic_write_json(target, rows)
        _cache.pop(str(target), None)


def put(repo: str, pr: int, verdict: Dict[str, Any], path: Optional[Path] = None,
        now: Optional[float] = None) -> Dict[str, Any]:
    """Store ``verdict`` for ``repo#pr``, counting the attempt; returns the stored row."""
    stored: Dict[str, Any] = {}

    def mutate(rows: Dict[str, Any]) -> None:
        old = rows.get(key(repo, pr)) if isinstance(rows.get(key(repo, pr)), dict) else {}
        stored.update(verdict)
        stored["attempts"] = int(old.get("attempts") or 0) + 1
        stored["judged_ts"] = now if now is not None else time.time()
        stored["judged_at"] = _now_iso()
        rows[key(repo, pr)] = stored

    _write(mutate, path)
    logger.info("ℹ️ proof verdict %s: %s %s", key(repo, pr), verdict.get("state"),
                verdict.get("reason") or "")
    return stored


def accept(repo: str, pr: int, path: Optional[Path] = None) -> Optional[Dict[str, Any]]:
    """The owner's "Looks fine" on a doubt: remembered with its time; ``None`` when there is no doubt."""
    found: Dict[str, Any] = {}

    def mutate(rows: Dict[str, Any]) -> None:
        row = rows.get(key(repo, pr))
        if not isinstance(row, dict) or row.get("state") != DOUBT:
            return
        row.setdefault("accepted_at", _now_iso())
        found.update(row)

    _write(mutate, path)
    if found:
        logger.info("✅ proof verdict %s: owner says it looks fine", key(repo, pr))
    return found or None


def record_filed(repo: str, pr: int, ref: str, url: str,
                 path: Optional[Path] = None) -> Optional[Dict[str, Any]]:
    """The owner filed a fix for the doubt as ``ref``: remembered; ``None`` when there is no doubt."""
    found: Dict[str, Any] = {}

    def mutate(rows: Dict[str, Any]) -> None:
        row = rows.get(key(repo, pr))
        if not isinstance(row, dict) or row.get("state") != DOUBT:
            return
        row["filed"] = {"ref": ref, "url": url, "at": _now_iso()}
        found.update(row)

    _write(mutate, path)
    if found:
        logger.info("✅ proof verdict %s: fix filed as %s", key(repo, pr), ref)
    return found or None


def handled(row: Dict[str, Any]) -> bool:
    """A doubt the owner has answered, set aside or filed: its row stops showing."""
    return row.get("state") == DOUBT and bool(row.get("accepted_at") or row.get("filed"))


def public(row: Dict[str, Any]) -> Dict[str, Any]:
    return {k: row.get(k) for k in _PUBLIC if k in row}


def attach(cards: List[Dict[str, Any]], path: Optional[Path] = None) -> List[Dict[str, Any]]:
    """Give each Done card with a stored proof its verdict, when one is on file.

    A card whose doubt the owner has handled is left out: the list returned is
    the one to show.
    """
    rows = None
    shown = []
    for card in cards:
        if card.get("proof") == "available" and isinstance(card.get("proof_pr"), int):
            if rows is None:
                rows = read_all(path)
            row = rows.get(key(str(card.get("repo") or ""), card["proof_pr"]))
            if isinstance(row, dict) and row.get("state") in STATES:
                if handled(row):
                    continue
                card["verdict"] = public(row)
        shown.append(card)
    return shown

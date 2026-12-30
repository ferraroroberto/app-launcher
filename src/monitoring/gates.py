"""The gates in flight on this PC, read from fleet-config's hooks-state files. Read-only.

``gate-inflight/<pid>.json`` is the row list: one per gate from queueing to
finish. A slot marker in ``gate-slots/`` means it runs here, a queue ticket that
it waits, and a ``remote_gate.py`` child process that it runs on a gate host. A
gate with none of these whose marker says ``"phase": "cheap"`` is starting: its
cheap checks run here before it queues. A running gate may name the stage it has
reached (``fleet_core/gate_stage.py`` in fleet-config).
A fact that cannot be established is ``unknown``: a file that cannot be read
never reads as "no gate", and a marker whose process is gone is no gate at all.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import statistics
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

import psutil

from src._json_io import read_json_or

logger = logging.getLogger(__name__)

OK = "ok"
UNKNOWN = "unknown"
RUNNING = "running"
WAITING = "waiting"
STARTING = "starting"
LOCAL = "local"

# The typical duration is the median of this many latest passing runs: recent
# enough to follow the suite as it grows, wide enough to absorb one slow run.
HISTORY_RUNS = 10
# A process created this long after its marker was written is another one that
# took over the pid. Marker times are whole seconds.
PID_REUSE_SLACK_S = 5.0

# The suffix is an issue number only when it is all digits (``ps1475`` is not).
_WORKTREE = re.compile(r"(?P<repo>.+)-wt-(?:(?P<issue>\d+)|.+)")
_RUNNER = "remote_gate.py"
_STAGE_KEYS = ("stage", "stage_index", "stage_total", "stage_started")

# path -> ((mtime_ns, size), rows): a poll re-reads a log only when it changed.
_LOG_CACHE: Dict[str, Tuple[Tuple[int, int], List[Dict[str, Any]]]] = {}


def process_alive(pid: int, started: Optional[float]) -> Optional[bool]:
    """Is the process that wrote a marker at ``started`` still there? ``None``: cannot be told."""
    try:
        created = psutil.Process(pid).create_time()
    except psutil.NoSuchProcess:
        return False
    except (psutil.Error, OSError, ValueError):
        return None
    return started is None or created <= started + PID_REUSE_SLACK_S


def gate_host(pid: int) -> Optional[str]:
    """The gate host this gate's ``remote_gate.py`` child was sent to, or ``None``."""
    try:
        for child in psutil.Process(pid).children(recursive=True):
            try:
                argv = child.cmdline()
            except (psutil.Error, OSError):
                continue
            if any(arg.endswith(_RUNNER) for arg in argv) and "--host" in argv[:-1]:
                return argv[argv.index("--host") + 1]
    except (psutil.Error, OSError):
        return None
    return None


def _epoch(value: Any) -> Optional[float]:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed.replace(tzinfo=parsed.tzinfo or timezone.utc).timestamp()


def _stage(row: Dict[str, Any]) -> Any:
    """``{name, index, total}``, ``None`` for a marker that names no stage, else ``unknown``."""
    if not any(key in row for key in _STAGE_KEYS):
        return None
    name, index, total, started = (row.get(key) for key in _STAGE_KEYS)
    # ``type`` rather than ``isinstance``: ``True`` is not stage 1.
    if (
        not isinstance(name, str)
        or not name.strip()
        or type(index) is not int
        or type(total) is not int
        or not 1 <= index <= total
        or _epoch(started) is None
    ):
        return UNKNOWN
    return {"name": name.strip(), "index": index, "total": total}


def _listing(folder: Path) -> Optional[List[str]]:
    """The ``.json`` names in ``folder``; empty when it was never made, ``None`` when unreadable."""
    try:
        with os.scandir(folder) as entries:
            return sorted(e.name for e in entries if e.name.endswith(".json"))
    except FileNotFoundError:
        return []
    except OSError:
        return None


def _slot_markers(folder: Path) -> Optional[Tuple[Dict[int, str], Set[int]]]:
    """``({pid: slot file name}, {queued pids})`` from the marker names alone."""
    names = _listing(folder)
    if names is None:
        return None
    holders: Dict[int, str] = {}
    queued: Set[int] = set()
    for name in names:
        parts = name.split(".")
        if len(parts) >= 4 and parts[0] == "gate" and parts[1].isdigit():
            holders[int(parts[1])] = name
        elif len(parts) >= 5 and parts[:2] == ["wait", "gate"] and parts[2].isdigit():
            queued.add(int(parts[2]))
    return holders, queued


def _slot_started(path: Path) -> Optional[float]:
    row = read_json_or(path, None, "gate slot marker", expect=dict)
    return _epoch(row.get("started")) if row else None


def _log_rows(path: Path) -> Optional[List[Dict[str, Any]]]:
    """A JSON-lines log's objects; empty when absent, ``None`` when unreadable."""
    try:
        stat = path.stat()
        stamp = (stat.st_mtime_ns, stat.st_size)
        cached = _LOG_CACHE.get(str(path))
        if cached is not None and cached[0] == stamp:
            return cached[1]
        text = path.read_text(encoding="utf-8", errors="replace")
    except FileNotFoundError:
        return []
    except OSError as exc:
        logger.warning("⚠️ gate history %s not read: %s", path.name, type(exc).__name__)
        return None
    rows: List[Dict[str, Any]] = []
    for line in text.splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict):
            rows.append(row)
    _LOG_CACHE[str(path)] = (stamp, rows)
    return rows


def checkout_key(checkout: Path) -> str:
    """The id fleet-config's lane log files a gate run under (``lane_log/store.py``)."""
    return hashlib.sha256(os.path.normcase(str(checkout.resolve())).encode("utf-8")).hexdigest()[:16]


def split_checkout(checkout: str) -> Tuple[str, Optional[int]]:
    """``(repo name, issue)`` for a checkout path; only a ``<repo>-wt-<N>`` worktree names an issue."""
    name = checkout.replace("\\", "/").rstrip("/").rsplit("/", 1)[-1]
    match = _WORKTREE.fullmatch(name)
    if not match:
        return name, None
    return match["repo"], int(match["issue"]) if match["issue"] else None


def typical_seconds(
    state_dir: Path, checkout: str, label: str
) -> Tuple[Optional[int], bool]:
    """``(median seconds of the repo's recent passing runs, history was readable)``.

    A gate run records only a hash of its working tree, so the repo's runs are
    found by hashing its primary checkout and the worktree of every issue the
    lane log names for it.
    """
    events = _log_rows(state_dir / "lane-events.jsonl")
    lanes = _log_rows(state_dir / "lane-log.jsonl")
    if events is None or lanes is None:
        return None, False
    repo, issue = split_checkout(checkout)
    primary = Path(checkout).parent / repo
    issues = {row["issue"] for row in lanes if row.get("repo") == repo and type(row.get("issue")) is int}
    if issue is not None:
        issues.add(issue)
    trees = [primary, *(primary.with_name(f"{repo}-wt-{n}") for n in issues)]
    try:
        keys = {checkout_key(tree) for tree in trees}
    except OSError:
        return None, False
    seconds = [
        row["seconds"]
        for row in events
        if row.get("kind") == "gate"
        and row.get("label") == label
        and row.get("exit") == 0
        and row.get("checkout_key") in keys
        and isinstance(row.get("seconds"), (int, float))
        and row["seconds"] > 0
    ]
    if not seconds:
        return None, True
    return round(statistics.median(seconds[-HISTORY_RUNS:])), True


def _order(row: Dict[str, Any]) -> Tuple[int, int]:
    """The row's place: running, starting, waiting, unknown; this PC before a host; oldest first."""
    away = row["where"] != LOCAL
    groups = {RUNNING: 1 if away else 0, STARTING: 2, WAITING: 4 if away else 3}
    return groups.get(row["status"], 5), -row["elapsed_seconds"]


def read(
    state_dir: Path,
    now: Optional[float] = None,
    alive: Callable[[int, Optional[float]], Optional[bool]] = process_alive,
    host_of: Callable[[int], Optional[str]] = gate_host,
) -> Dict[str, Any]:
    """``{"state": ok|unknown, "gates": [...]}``, the gates in :func:`_order`.

    ``state`` is ``unknown`` when any file that names a gate could not be read;
    the rows that could be read are still listed.
    """
    now = datetime.now(timezone.utc).timestamp() if now is None else now
    folder = state_dir / "gate-inflight"
    names = _listing(folder)
    if names is None:
        return {"state": UNKNOWN, "gates": []}
    slots = _slot_markers(state_dir / "gate-slots")
    state = OK if slots is not None else UNKNOWN
    gates: List[Dict[str, Any]] = []
    for name in names:
        stem = name[: -len(".json")]
        pid = int(stem) if stem.isdigit() else None
        row = read_json_or(folder / name, None, "gate marker")
        if row is None and not (folder / name).exists():
            continue  # the gate finished between the listing and the read
        checkout = row.get("repo") if isinstance(row, dict) else None
        started = _epoch(row.get("started")) if isinstance(row, dict) else None
        if pid is None or not isinstance(checkout, str) or not checkout or started is None:
            # A dead writer's broken marker hides no gate.
            if pid is None or alive(pid, None) is not False:
                state = UNKNOWN
            continue
        live = alive(pid, started)
        if live is False:
            continue
        label = str(row.get("label") or "gate")
        gates.append(_gate_row(state_dir, checkout, label, row, started, now, pid, live, slots, host_of))
    gates.sort(key=_order)
    return {"state": state, "gates": gates}


def _gate_row(
    state_dir: Path,
    checkout: str,
    label: str,
    marker: Dict[str, Any],
    started: float,
    now: float,
    pid: int,
    live: Optional[bool],
    slots: Optional[Tuple[Dict[int, str], Set[int]]],
    host_of: Callable[[int], Optional[str]],
) -> Dict[str, Any]:
    repo, issue = split_checkout(checkout)
    status, where, since = UNKNOWN, UNKNOWN, started
    if live and slots is not None:
        holders, queued = slots
        # A ticket outranks a slot marker: a queued gate can leave one behind.
        if pid in queued:
            status, where = WAITING, LOCAL
        elif pid in holders:
            status, where = RUNNING, LOCAL
            since = _slot_started(state_dir / "gate-slots" / holders[pid]) or started
        else:
            host = host_of(pid)
            if host:
                status, where = RUNNING, host
            elif marker.get("phase") == "cheap":
                status, where = STARTING, LOCAL
    typical, history_read = typical_seconds(state_dir, checkout, label)
    return {
        "repo": repo,
        "issue": issue,
        "label": label,
        "status": status,
        "where": where,
        "stage": _stage(marker) if status == RUNNING else None,
        "elapsed_seconds": max(0, round(now - started)),
        # Time actually running, which the estimate compares: queueing is not progress.
        "run_seconds": max(0, round(now - since)) if status == RUNNING else None,
        "typical_seconds": typical,
        "history": "known" if typical is not None else ("none" if history_read else UNKNOWN),
    }

"""Each live session's share of this machine's CPU, from the hub's lane figures.

The hub attributes CPU and memory to a *lane* (an agent process and everything
under it); the launcher knows sessions. They meet on the agent process: every
session's child environment carries ``APP_LAUNCHER_SESSION_ID``, and the hub
names a lane either ``<repo>@<agent pid>-<start>`` or ``<repo>#<issue>``.

**No reading is its own state.** A session with no agent process here, a hub
that is off, on another machine, unreachable or itself ``unknown``, and a
session whose lane is not listed all give ``None``, never zero.

:func:`machine` passes on the hub's totals for the whole machine by owner,
from the latest sample, unsmoothed. It is the only source of the machine's CPU
percent on the page: :func:`header_reading` puts it into the header's reading.

The figure is the mean of the samples of the last :data:`SMOOTH_SECONDS`.
``hot`` turns on above :data:`HOT_ABOVE` and off only below
:data:`COOL_BELOW`, so a lane hovering at the line does not flicker.
"""

from __future__ import annotations

import logging
import threading
import time
from typing import Any, Dict, Iterable, List, Mapping, Optional, Set, Tuple
from urllib.parse import urlsplit

import psutil

from src.clients import hub_lanes

logger = logging.getLogger(__name__)

SESSION_ENV = "APP_LAUNCHER_SESSION_ID"
HOT_ABOVE = 25.0
COOL_BELOW = 20.0
SMOOTH_SECONDS = 10.0
#: A lane unseen this long starts over: an old ``hot`` says nothing about now.
_FORGET_SECONDS = 30.0
_OK_CACHE_SECONDS = 4.0
_FAILED_CACHE_SECONDS = 10.0
_PIDS_CACHE_SECONDS = 4.0
# The process names that can be an agent's own process. Reading an environment
# costs a handle per process, so only these are asked.
_AGENT_NAMES = frozenset({"claude", "codex", "pi", "copilot", "agy", "grok", "node"})
_LOCAL_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
_MAX_PROCESSES = 40
# The hub's owner types, as the launcher groups them. An unknown owner and CPU
# no process was read for are "other": neither is a lane, Job or app.
_OWNER_GROUPS = (
    ("lane", ("lane",)), ("job", ("job",)), ("app", ("app",)),
    ("other", ("other", "unknown", "unseen")), ("idle", ("idle",)),
)

_lock = threading.Lock()
# (pid, create_time) -> the session id in that process's environment ("" none).
_env_seen: Dict[Tuple[int, float], str] = {}
_pids: Dict[str, Set[int]] = {}
_pids_until = 0.0
_lanes: Optional[Dict[str, Any]] = None
_lanes_until = 0.0
# lane key -> {"samples": [(sampled_at, percent)], "hot": bool, "seen": monotonic}
_smoothed: Dict[str, Dict[str, Any]] = {}
_was_unknown = False


def _scan_session_pids() -> Dict[str, Set[int]]:
    """Session id -> the agent pids that carry it. Blocking."""
    found: Dict[str, Set[int]] = {}
    alive: Set[Tuple[int, float]] = set()
    for proc in psutil.process_iter(["name", "create_time"]):
        name = (proc.info.get("name") or "").lower()
        if name.rsplit(".", 1)[0] not in _AGENT_NAMES:
            continue
        key = (proc.pid, proc.info.get("create_time") or 0.0)
        alive.add(key)
        sid = _env_seen.get(key)
        if sid is None:
            try:
                sid = proc.environ().get(SESSION_ENV, "")
            except (psutil.Error, OSError):
                sid = ""   # another user's process: not one of our sessions
            _env_seen[key] = sid
        if sid:
            found.setdefault(sid, set()).add(proc.pid)
    for gone in set(_env_seen) - alive:
        del _env_seen[gone]
    return found


def session_pids(now: Optional[float] = None) -> Dict[str, Set[int]]:
    global _pids, _pids_until
    now = time.monotonic() if now is None else now
    with _lock:
        if now >= _pids_until:
            try:
                _pids = _scan_session_pids()
            except (psutil.Error, OSError) as exc:
                logger.warning("⚠️ lane load: the process list could not be read: %s", exc)
                _pids = {}
            _pids_until = now + _PIDS_CACHE_SECONDS
        return _pids


def _is_local(base_url: str) -> bool:
    """A hub elsewhere measures another machine: its lanes are not ours."""
    return (urlsplit(base_url).hostname or "") in _LOCAL_HOSTS


def _note(unknown: bool, why: str) -> None:
    global _was_unknown
    if unknown and not _was_unknown:
        logger.info("⚠️ lane load unknown: %s", why)
    elif _was_unknown and not unknown:
        logger.info("✅ lane load readable again")
    _was_unknown = unknown


def _read_lanes(base_url: str, now: float) -> Optional[Dict[str, Any]]:
    """The hub's lane sample when it is usable, else ``None``. Cached."""
    global _lanes, _lanes_until
    with _lock:
        if now < _lanes_until:
            return _lanes
    why = ""
    try:
        body = hub_lanes.lanes(base_url)
    except hub_lanes.HubLanesError as exc:
        body, why = None, str(exc)
    usable = (
        isinstance(body, dict) and body.get("state") == "ok"
        and isinstance(body.get("lanes"), list)
    )
    if not usable and not why:
        why = str(body.get("reason") if isinstance(body, dict) else "not a lane sample")
    with _lock:
        _note(not usable, why)
        _lanes = body if usable else None
        _lanes_until = now + (_OK_CACHE_SECONDS if usable else _FAILED_CACHE_SECONDS)
        return _lanes


def _lane_for(rows: List[Any], pids: Set[int], issue: str) -> Optional[Dict[str, Any]]:
    by_issue = None
    wanted = (issue or "").lower()
    for row in rows:
        if not isinstance(row, dict):
            continue
        key = str(row.get("key") or "")
        _, at, tail = key.rpartition("@")
        if at and tail.split("-", 1)[0].isdigit() and int(tail.split("-", 1)[0]) in pids:
            return row
        if wanted and key.lower() == wanted:
            by_issue = row
    return by_issue


def _smooth(key: str, sampled_at: float, percent: float, now: float) -> Tuple[float, bool]:
    with _lock:
        state = _smoothed.get(key)
        if state is None or now - state["seen"] > _FORGET_SECONDS:
            state = _smoothed[key] = {"samples": [], "hot": False, "seen": now}
        state["seen"] = now
        samples = [s for s in state["samples"] if 0 <= sampled_at - s[0] < SMOOTH_SECONDS]
        if not samples or samples[-1][0] != sampled_at:
            samples.append((sampled_at, percent))
        state["samples"] = samples
        mean = sum(s[1] for s in samples) / len(samples)
        if mean > HOT_ABOVE:
            state["hot"] = True
        elif mean < COOL_BELOW:
            state["hot"] = False
        for gone in [k for k, v in _smoothed.items() if now - v["seen"] > _FORGET_SECONDS]:
            del _smoothed[gone]
        return mean, state["hot"]


def _reading(row: Mapping[str, Any], sampled_at: float, now: float) -> Optional[Dict[str, Any]]:
    percent, cores, memory = row.get("cpu_percent"), row.get("cores"), row.get("memory_mb")
    if not isinstance(percent, (int, float)) or not isinstance(cores, int) or cores < 1:
        return None
    mean, hot = _smooth(str(row.get("key")), sampled_at, max(0.0, min(100.0, float(percent))), now)
    return {
        "percent": round(mean),
        "hot": hot,
        "cores_used": round(mean * cores / 100.0, 1),
        "cores": cores,
        "memory_mb": round(memory) if isinstance(memory, (int, float)) else None,
    }


def readings(
    base_url: str,
    sessions: Iterable[Tuple[str, str]],
    now: Optional[float] = None,
) -> Dict[str, Dict[str, Any]]:
    """``{session_id: reading}`` for the ``(session_id, issue)`` pairs that have one.

    Blocking. A session missing from the answer is unknown.
    """
    if not base_url or not _is_local(base_url):
        return {}
    now = time.monotonic() if now is None else now
    pids = session_pids(now)
    wanted = [(sid, issue, pids[sid]) for sid, issue in sessions if sid in pids]
    if not wanted:
        return {}
    body = _read_lanes(base_url, now)
    if body is None:
        return {}
    sampled_at = body.get("sampled_at")
    if not isinstance(sampled_at, (int, float)):
        return {}
    out: Dict[str, Dict[str, Any]] = {}
    for sid, issue, own in wanted:
        row = _lane_for(body["lanes"], own, issue)
        reading = None if row is None else _reading(row, float(sampled_at), now)
        if reading is not None:
            out[sid] = reading
    return out


def _percent_of(entry: Any) -> Optional[float]:
    value = entry.get("cpu_percent") if isinstance(entry, dict) else None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return max(0.0, min(100.0, float(value)))


def machine(base_url: str, now: Optional[float] = None) -> Dict[str, Any]:
    """The machine's CPU and its split by owner, from the hub's totals. Blocking.

    ``state`` is ``ok`` or ``unknown``; an incomplete answer is ``unknown`` as a
    whole, so a missing owner never reads as zero.
    """
    unknown = {"state": "unknown", "percent": None, "owners": None}
    if not base_url or not _is_local(base_url):
        return unknown
    body = _read_lanes(base_url, time.monotonic() if now is None else now)
    if body is None:
        return unknown
    owners = body.get("owners")
    total = _percent_of(body.get("machine"))
    if not isinstance(owners, dict) or total is None:
        return unknown
    sums: Dict[str, float] = {}
    for group, kinds in _OWNER_GROUPS:
        parts = [_percent_of(owners.get(kind)) for kind in kinds]
        if any(part is None for part in parts):
            return unknown
        sums[group] = sum(parts)
    return {"state": "ok", "percent": round(total), "owners": _whole_shares(sums, round(total))}


def _whole_shares(sums: Mapping[str, float], percent: int) -> List[Dict[str, Any]]:
    """Whole-number shares that add up to the number shown: the busy owners to
    ``percent``, idle to the rest. The largest fractions take the spare points.
    A share under one point that takes none stays as read, shown as "<1%"."""
    busy = [group for group in sums if group != "idle"]
    shares = {group: int(sums[group]) for group in busy}
    spare = max(0, percent - sum(shares.values()))
    for group in sorted(busy, key=lambda g: sums[g] - shares[g], reverse=True)[:spare]:
        shares[group] += 1
    out = [{"id": group, "percent": shares[group] or round(sums[group], 1)} for group in busy]
    return out + [{"id": "idle", "percent": 100 - percent}]


def header_reading(sampled: Mapping[str, Any], cpu: Mapping[str, Any]) -> Dict[str, Any]:
    """The ``GET /api/system/load`` body: the sampler's rows and level around the
    hub's ``cpu``. The sampler's own percent is dropped, never a fallback, and
    "everything else" is what the rows leave of the hub's total."""
    body = {key: value for key, value in sampled.items() if key != "cpu_percent"}
    cores = body.get("cores")
    body["other_cores"] = None
    if cpu.get("state") == "ok" and cores:
        listed = sum(row["cores"] for row in body.get("top") or [])
        body["other_cores"] = round(max(0.0, cpu["percent"] * cores / 100.0 - listed), 2)
    body["cpu"] = dict(cpu)
    return body


def processes(base_url: str, sid: str) -> Dict[str, Any]:
    """The processes of one session's lane, busiest first. Blocking.

    ``state`` is ``ok`` or ``unknown``; only ``ok`` carries a list.
    """
    unknown = {"state": "unknown", "processes": None}
    if not base_url or not _is_local(base_url):
        return unknown
    own = session_pids().get(sid)
    if not own:
        return unknown
    try:
        body = hub_lanes.processes(base_url)
    except hub_lanes.HubLanesError as exc:
        logger.info("⚠️ lane load: process list unavailable: %s", exc)
        return unknown
    if not isinstance(body, dict) or body.get("state") != "ok" or not isinstance(body.get("processes"), list):
        return unknown
    rows: List[Dict[str, Any]] = []
    for proc in body["processes"]:
        lane = ((proc or {}).get("owner") or {}).get("lane") or {}
        if lane.get("session_pid") not in own:
            continue
        rows.append({
            key: proc.get(key) for key in ("pid", "name", "entry", "cpu_percent", "memory_mb")
        })
    rows.sort(key=lambda r: (r["cpu_percent"] or 0.0, r["memory_mb"] or 0.0), reverse=True)
    return {"state": "ok", "processes": rows[:_MAX_PROCESSES], "total": len(rows)}


def reset() -> None:
    """Drop every cache and the smoothing history."""
    global _pids, _pids_until, _lanes, _lanes_until, _was_unknown
    with _lock:
        _env_seen.clear()
        _smoothed.clear()
        _pids, _pids_until = {}, 0.0
        _lanes, _lanes_until = None, 0.0
        _was_unknown = False

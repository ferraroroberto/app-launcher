"""Box load behind the page header's CPU reading.

When the Board or the Code tab feels slow, the header's reading answers "is
the box loaded?" and its sheet answers "by what?": total CPU, memory, and
the top three groups of processes by cores used over the last sample window
(processes sharing a display name are summed, with a count), and an
"everything else" remainder so the rows add up to the CPU line.

**One shared sampler, never a per-request scan.** A background tick
(:func:`tick_forever`, started from the webapp lifespan) samples every
:data:`TICK_SECONDS` while someone is asking (a read within
:data:`DEMAND_WINDOW_SECONDS`) and idles otherwise. ``GET /api/system/load``
only reads the cached sample (:func:`read`).

**Cheap by construction.** psutil's per-process ``cpu_times()`` costs ~1 ms
a process on Windows (measured: ~600 ms of CPU for ~560 processes, about 12%
of a core every 5 s). One ``NtQuerySystemInformation(SystemProcessInformation)``
call returns every process's name and CPU times at once, in a few
milliseconds, so the Windows sampler uses that. Command lines are read only
for the interpreters inside the shown groups (capped per group), to name a
script and the repo folder it runs in.

**The colour is about minutes, not a moment.** The reading's ``level`` comes
from rolling averages (:class:`CpuTrend`), never from one sample. Its input is
the whole box's two cumulative CPU counters, recorded every
:data:`TICK_SECONDS` whether or not anyone is asking: well under a millisecond
a tick, and without it a 5-minute average would need a page held open for 5
minutes.

**Unknown is its own state.** No sample yet (``warming``), a sample older
than :data:`MAX_AGE_SECONDS` (``stale``: the tick died or stalled) or a
sampler that raised (``error``) all read ``unknown``, never ``0%``.

**The PC's private IP** (:func:`private_ip`) rides the same sheet: the address
the PC reaches the network from, for opening the launcher from another device.

Breadcrumbs go to ``webapp/slow-requests.log`` (the ``launcher.slowreq``
logger): the live webapp's own stdout carries no INFO line.
"""

from __future__ import annotations

import asyncio
import ctypes
import functools
import ipaddress
import logging
import os
import socket
import struct
import sys
import threading
import time
from collections import deque
from dataclasses import dataclass
from typing import Any, Deque, Dict, Iterable, List, Optional, Tuple

import psutil

from src import fake_machine
from src.request_timing import TimedExecutor

breadcrumbs = logging.getLogger("launcher.slowreq")

TICK_SECONDS = 5.0
# How often the tick wakes to check demand; the work only happens on a due tick.
WAKE_SECONDS = 1.0
# The first sample after a baseline publishes this soon, so a page that just
# opened waits ~2 s for its first reading, not a whole tick.
FIRST_WINDOW_SECONDS = 2.0
DEMAND_WINDOW_SECONDS = 60.0
MAX_AGE_SECONDS = 3 * TICK_SECONDS
# The reading's two lines: an average at or over the percent, across the window.
ATTENTION_PERCENT = 80.0
ATTENTION_WINDOW_SECONDS = 120.0
DANGER_PERCENT = 95.0
DANGER_WINDOW_SECONDS = 300.0
# A level is let go only after its average has stayed under the line this long,
# so a box hovering on the line does not flicker.
CLEAR_AFTER_SECONDS = 60.0
# A longer hole between two counter readings means the PC slept or the loop was
# held: the average restarts rather than span it.
TREND_GAP_SECONDS = 60.0
TOP_N = 3
# The sampler's own thread: a slow process walk then stalls only the header's
# reading, never a request on the loop's shared default pool.
_TICK_POOL = TimedExecutor("system-load-tick", max_workers=1)
# Command lines are read for at most this many processes of one shown group
# (largest first), so a 200-worker pytest tree cannot make a sample slow. The
# rest keep the bare image name, which merges into the same row when the
# group was one script anyway.
CMDLINE_READ_CAP = 24
# How far up from a script or working directory to look for a repo's ``.git``.
OWNER_WALK_LEVELS = 8
# A sample slower than this leaves a breadcrumb: sampling must stay cheap.
SLOW_SAMPLE_SECONDS = 0.25

# Interpreters whose bare name says nothing ("python 3.1 cores"): their
# script or ``-m`` module is added as a hint, never the command line itself.
_INTERPRETERS = frozenset({"python", "pythonw", "py", "node"})
# Interpreter options whose value is the next argument, not the script.
_VALUE_OPTIONS = frozenset({"-X", "-W", "--check-hash-based-pycs", "-r", "--require"})

LEVEL_NORMAL = "normal"
LEVEL_ATTENTION = "attention"
LEVEL_DANGER = "danger"
LEVEL_UNKNOWN = "unknown"


@dataclass(frozen=True)
class ProcLoad:
    """One row: every busy process sharing a display name, summed."""

    name: str
    cores: float
    count: int = 1
    # The repo or worktree folder the whole group runs in; None when unknown
    # or when the group spans several. A folder name, never a path.
    owner: Optional[str] = None


@dataclass(frozen=True)
class Sample:
    at: float  # time.monotonic() when taken
    window_seconds: float  # the span its averages cover
    cpu_percent: float
    mem_used: int
    mem_total: int
    cores: Optional[int]  # logical CPUs, so "3.1 cores" reads against the box
    top: Tuple[ProcLoad, ...]
    # CPU in cores that the rows do not explain (small processes, kernel and
    # interrupt time), so rows + this equal the CPU line. None without a core count.
    other_cores: Optional[float] = None


@dataclass
class _Baseline:
    at: float
    busy: float
    total: float
    procs: Dict[Tuple[int, int], Tuple[str, float]]


class CpuTrend:
    """The CPU's rolling averages and the level they hold. Pure: the caller
    feeds it ``(time, busy seconds, total seconds)`` counter readings.

    A window counts only once the readings cover all of it, so a short burst
    right after start never colours the number.
    """

    _LINES = (
        (LEVEL_DANGER, DANGER_PERCENT, DANGER_WINDOW_SECONDS),
        (LEVEL_ATTENTION, ATTENTION_PERCENT, ATTENTION_WINDOW_SECONDS),
    )

    def __init__(self) -> None:
        self._points: Deque[Tuple[float, float, float]] = deque()
        # A held level -> when its average went under the line (None: still over).
        self._held: Dict[str, Optional[float]] = {}

    def add(self, at: float, busy: float, total: float) -> None:
        if self._points and at - self._points[-1][0] > TREND_GAP_SECONDS:
            self.reset()
        self._points.append((at, busy, total))
        # Keep exactly one reading as old as the longest window.
        while len(self._points) > 1 and at - self._points[1][0] >= DANGER_WINDOW_SECONDS:
            self._points.popleft()
        for level, percent, window in self._LINES:
            average = self._average(window)
            if average is not None and average >= percent:
                self._held[level] = None
            elif level in self._held:
                since = self._held[level]
                if since is None:
                    self._held[level] = at
                elif at - since >= CLEAR_AFTER_SECONDS:
                    del self._held[level]

    def _average(self, window: float) -> Optional[float]:
        """Percent busy over the last ``window`` seconds; None until covered."""
        now, busy, total = self._points[-1]
        for at, busy_then, total_then in reversed(self._points):
            if now - at >= window:
                span = total - total_then
                return 100.0 * (busy - busy_then) / span if span > 0 else None
        return None

    def last_at(self) -> Optional[float]:
        return self._points[-1][0] if self._points else None

    def level(self) -> str:
        return next((level for level, _, _ in self._LINES if level in self._held), LEVEL_NORMAL)

    def covered(self) -> bool:
        """Whether the readings span the shortest window, so ``level`` rests on an average."""
        return bool(self._points) and self._average(ATTENTION_WINDOW_SECONDS) is not None

    def reset(self) -> None:
        self._points.clear()
        self._held.clear()


_lock = threading.Lock()
_baseline: Optional[_Baseline] = None
_latest: Optional[Sample] = None
_trend = CpuTrend()
_trend_failed = False
_last_demand = 0.0
_last_error: Optional[str] = None


# --------------------------------------------------------------- sources


# (pid, create time) -> (image name, cumulative CPU seconds). The create time
# keeps a reused PID from reading as one process's delta.
ProcTimes = Dict[Tuple[int, int], Tuple[str, float]]

_SYSTEM_PROCESS_INFORMATION = 5
_STATUS_INFO_LENGTH_MISMATCH = ctypes.c_long(0xC0000004).value


@functools.lru_cache(maxsize=1)
def _nt_query_system_information() -> Any:
    query = ctypes.WinDLL("ntdll").NtQuerySystemInformation
    query.restype = ctypes.c_long
    query.argtypes = [ctypes.c_ulong, ctypes.c_void_p, ctypes.c_ulong, ctypes.POINTER(ctypes.c_ulong)]
    return query


def _windows_process_times() -> ProcTimes:
    """Every process's name and CPU seconds, in one system call.

    Parses ``SYSTEM_PROCESS_INFORMATION`` (64-bit layout): CreateTime at
    +32, UserTime +40, KernelTime +48 (100 ns units), ImageName length +56
    and buffer +64, UniqueProcessId +80.
    """
    query = _nt_query_system_information()
    size = 1 << 20
    while True:
        buf = ctypes.create_string_buffer(size)
        needed = ctypes.c_ulong(0)
        status = query(_SYSTEM_PROCESS_INFORMATION, buf, size, ctypes.byref(needed))
        if status == _STATUS_INFO_LENGTH_MISMATCH:
            size = max(size * 2, needed.value + 65536)
            continue
        if status != 0:
            raise OSError(f"NtQuerySystemInformation failed: 0x{status & 0xFFFFFFFF:08X}")
        break
    out: ProcTimes = {}
    offset = 0
    while True:
        (next_offset,) = struct.unpack_from("<I", buf, offset)
        create, user, kernel = struct.unpack_from("<qqq", buf, offset + 32)
        (name_len,) = struct.unpack_from("<H", buf, offset + 56)
        (name_ptr,) = struct.unpack_from("<Q", buf, offset + 64)
        (pid,) = struct.unpack_from("<Q", buf, offset + 80)
        # PID 0 is the Idle "process": its time is the box doing nothing.
        if pid:
            name = ctypes.wstring_at(name_ptr, name_len // 2) if name_ptr and name_len else ""
            out[(pid, create)] = (name, (user + kernel) / 1e7)
        if not next_offset:
            break
        offset += next_offset
    return out


def _psutil_process_times() -> ProcTimes:
    out: ProcTimes = {}
    for proc in psutil.process_iter(["name", "cpu_times", "create_time"]):
        info = proc.info
        times = info.get("cpu_times")
        if not proc.pid or times is None:
            continue
        create = int((info.get("create_time") or 0) * 1e6)
        out[(proc.pid, create)] = (info.get("name") or "", times.user + times.system)
    return out


def _process_times() -> ProcTimes:
    if sys.platform == "win32" and ctypes.sizeof(ctypes.c_void_p) == 8:
        return _windows_process_times()
    return _psutil_process_times()


def _cpu_busy_total() -> Tuple[float, float]:
    """(busy, total) CPU seconds across every core, cumulative since boot."""
    times = psutil.cpu_times()
    total = sum(times)
    return total - times.idle, total


def _memory() -> Tuple[int, int]:
    mem = psutil.virtual_memory()
    return mem.total - mem.available, mem.total


def _cmdline(pid: int) -> List[str]:
    try:
        return psutil.Process(pid).cmdline()
    except (psutil.Error, OSError):
        return []


def _cwd(pid: int) -> str:
    try:
        return psutil.Process(pid).cwd()
    except (psutil.Error, OSError):
        return ""


# --------------------------------------------------------------- pure rules


def display_name(image: str, cmdline: Iterable[str]) -> str:
    """The process's name for the sheet: never a path or a command line.

    ``python.exe -m pytest ...`` reads ``python (pytest)``; a script reads its
    file stem (``python (launcher)``); anything else is its bare image name.
    """
    stem = _image_stem(image)
    if stem.lower() not in _INTERPRETERS:
        return stem or "?"
    kind, target = _interpreter_target(cmdline)
    if kind == "module":
        hint = target.split(".")[0]
    elif kind == "script":
        hint = os.path.splitext(os.path.basename(target.replace("\\", "/")))[0]
    else:
        hint = ""
    return f"{stem} ({hint})" if hint else stem


def _image_stem(image: str) -> str:
    base = os.path.basename(image or "")
    return base[:-4] if base.lower().endswith(".exe") else base


def _interpreter_target(cmdline: Iterable[str]) -> Tuple[str, str]:
    """What an interpreter was asked to run: ``("module", name)``,
    ``("script", path)`` or ``("", "")`` for ``-c`` or nothing."""
    args = list(cmdline)[1:]
    skip_value = False
    for i, arg in enumerate(args):
        if skip_value:
            skip_value = False
            continue
        if arg == "-m" and i + 1 < len(args):
            return "module", args[i + 1]
        if arg == "-c":
            break
        if arg.startswith("-"):
            skip_value = arg in _VALUE_OPTIONS
            continue
        return "script", arg
    return "", ""


def _repo_folder(path: str) -> Optional[str]:
    """The name of the nearest folder at or above ``path`` holding a ``.git``
    (a directory in a repo, a file in a worktree), or None. A folder name only."""
    if not path:
        return None
    here = os.path.abspath(path)
    for _ in range(OWNER_WALK_LEVELS):
        if os.path.exists(os.path.join(here, ".git")):
            return os.path.basename(here) or None
        parent = os.path.dirname(here)
        if parent == here:
            break
        here = parent
    return None


def _owner_of(pid: int, cmdline: List[str]) -> Optional[str]:
    """The repo or worktree folder this process works in: its script's, else its cwd's."""
    kind, target = _interpreter_target(cmdline)
    if kind == "script":
        found = _repo_folder(os.path.dirname(target))
        if found:
            return found
    return _repo_folder(_cwd(pid))


def process_owner(pid: int) -> Optional[str]:
    """The repo or worktree folder a live process works in, else None (also
    when the process is gone or its command line cannot be read)."""
    return _owner_of(pid, _cmdline(pid))


def _top(before: ProcTimes, after: ProcTimes, elapsed: float) -> List[ProcLoad]:
    """The busiest groups of processes over the window.

    Load spread over many processes (a CPU burn, pytest workers, a browser
    tree) never shows as one process, so processes are summed by display name
    first. The image name is free, so groups are first ranked by that and the
    top :data:`TOP_N` kept; only an interpreter's group needs command lines to
    tell scripts apart, and only those are read, capped per group.
    """
    by_image: Dict[str, List[Tuple[int, str, float]]] = {}
    for key, (image, seconds) in after.items():
        # A process born inside the window spent all its CPU time inside it,
        # so it counts from zero: a short pytest worker must not hide.
        prev = before.get(key)
        cores = (seconds - (prev[1] if prev else 0.0)) / elapsed
        if cores > 0:
            by_image.setdefault(_image_stem(image).lower(), []).append((key[0], image, cores))
    ranked = sorted(by_image.values(), key=lambda members: sum(m[2] for m in members), reverse=True)
    rows: List[ProcLoad] = []
    for members in ranked[:TOP_N]:
        members.sort(key=lambda m: m[2], reverse=True)
        if _image_stem(members[0][1]).lower() not in _INTERPRETERS:
            rows.append(ProcLoad(display_name(members[0][1], []), sum(m[2] for m in members), len(members)))
            continue
        groups: Dict[str, List[float]] = {}
        owners: Dict[str, set] = {}
        for i, (pid, image, cores) in enumerate(members):
            cmdline = _cmdline(pid) if i < CMDLINE_READ_CAP else []
            name = display_name(image, cmdline)
            groups.setdefault(name, []).append(cores)
            if i < CMDLINE_READ_CAP:
                owner = _owner_of(pid, cmdline)
                if owner:
                    owners.setdefault(name, set()).add(owner)
        for name, parts in groups.items():
            found = owners.get(name, set())
            rows.append(ProcLoad(name, sum(parts), len(parts), next(iter(found)) if len(found) == 1 else None))
    rows.sort(key=lambda r: r.cores, reverse=True)
    return rows[:TOP_N]


# --------------------------------------------------------------- sampler


def tick_once(now: Optional[float] = None) -> Optional[Sample]:
    """Baseline or sample, whichever is due. Blocking; the tick runs it off the loop.

    A missing or stale baseline (demand lapsed) is re-taken and the last sample
    dropped, so a reading never describes the far side of an idle gap.
    """
    global _baseline, _latest, _last_error
    now = time.monotonic() if now is None else now
    with _lock:
        baseline = _baseline
        has_sample = _latest is not None
    if baseline is None or now - baseline.at > 2 * TICK_SECONDS:
        busy, total = _cpu_busy_total()
        procs = _process_times()
        with _lock:
            _baseline = _Baseline(now, busy, total, procs)
            _latest = None
        return None
    due = TICK_SECONDS if has_sample else FIRST_WINDOW_SECONDS
    if now - baseline.at < due:
        return None

    started = time.perf_counter()
    busy, total = _cpu_busy_total()
    procs = _process_times()
    used, mem_total = _memory()
    elapsed = now - baseline.at
    total_delta = total - baseline.total
    cpu = 100.0 * (busy - baseline.busy) / total_delta if total_delta > 0 else 0.0
    rows = _top(baseline.procs, procs, elapsed)
    cpu = max(0.0, min(100.0, cpu))
    logical = psutil.cpu_count() or None
    other = None if logical is None else round(max(0.0, cpu / 100.0 * logical - sum(r.cores for r in rows)), 2)
    top = tuple(ProcLoad(r.name, round(r.cores, 2), r.count, r.owner) for r in rows)
    sample = Sample(now, elapsed, cpu, used, mem_total, logical, top, other)
    took = time.perf_counter() - started
    with _lock:
        _baseline = _Baseline(now, busy, total, procs)
        _latest = sample
        if _last_error is not None:
            breadcrumbs.info("✅ system load sampler recovered")
        _last_error = None
    if took > SLOW_SAMPLE_SECONDS:
        breadcrumbs.warning("⚠️ system load sample took %.2fs (budget %.2fs)", took, SLOW_SAMPLE_SECONDS)
    return sample


def record_trend(now: Optional[float] = None) -> None:
    """Add one counter reading to the trend when a tick is due. Cheap enough
    for the loop. A failed read drops the trend: unread never colours."""
    global _trend_failed
    now = time.monotonic() if now is None else now
    with _lock:
        last = _trend.last_at()
    if last is not None and now - last < TICK_SECONDS:
        return
    try:
        busy, total = _cpu_busy_total()
    except Exception:  # noqa: BLE001 — a failed read must not end the tick loop
        with _lock:
            _trend.reset()
        if not _trend_failed:
            breadcrumbs.exception("❌ CPU counters unreadable; the header stays uncoloured")
        _trend_failed = True
        return
    with _lock:
        _trend.add(now, busy, total)
    _trend_failed = False


def _demanded() -> bool:
    with _lock:
        return time.monotonic() - _last_demand <= DEMAND_WINDOW_SECONDS


async def tick_forever() -> None:
    """Record the trend every TICK_SECONDS; sample the processes only while the
    header polls."""
    global _last_error
    while True:
        await asyncio.sleep(WAKE_SECONDS)
        record_trend()
        if not _demanded():
            continue
        try:
            await asyncio.get_running_loop().run_in_executor(_TICK_POOL, tick_once)
        except Exception as exc:  # noqa: BLE001 — a failed tick must not end the loop
            with _lock:
                first = _last_error is None
                _last_error = f"{type(exc).__name__}: {exc}"
            if first:
                breadcrumbs.exception("❌ system load sample failed; the header reads unknown")


def read(now: Optional[float] = None) -> Dict[str, Any]:
    """The cached reading, for ``GET /api/system/load``. Never samples."""
    global _last_demand
    if fake_machine.enabled():
        return fake_machine.load_reading()
    now = time.monotonic() if now is None else now
    with _lock:
        _last_demand = now
        latest = _latest
        level = _trend.level()
        error = _last_error
    reason: Optional[str] = None
    if error is not None:
        reason = "error"
    elif latest is None:
        reason = "warming"
    elif now - latest.at > MAX_AGE_SECONDS:
        reason = "stale"
    if reason is not None:
        return {
            "level": LEVEL_UNKNOWN,
            "reason": reason,
            "cpu_percent": None,
            "memory": None,
            "top": [],
            "other_cores": None,
            "cores": None,
            "age_seconds": None if latest is None else round(now - latest.at, 1),
        }
    return {
        "level": level,
        "reason": None,
        "cpu_percent": round(latest.cpu_percent, 1),
        "memory": {
            "used_bytes": latest.mem_used,
            "total_bytes": latest.mem_total,
            "percent": round(100.0 * latest.mem_used / latest.mem_total, 1) if latest.mem_total else None,
        },
        "top": [
            {"name": p.name, "cores": p.cores, "count": p.count, "owner": p.owner} for p in latest.top
        ],
        "other_cores": latest.other_cores,
        "cores": latest.cores,
        "age_seconds": round(now - latest.at, 1),
    }


def trend_level(now: Optional[float] = None) -> str:
    """The level from the always-recorded averages alone, which needs no page asking.

    ``unknown`` until they cover their window, or once the tick has stalled.
    """
    if fake_machine.enabled():
        return LEVEL_NORMAL
    now = time.monotonic() if now is None else now
    with _lock:
        last = _trend.last_at()
        if last is None or now - last > MAX_AGE_SECONDS or not _trend.covered():
            return LEVEL_UNKNOWN
        return _trend.level()


def reset() -> None:
    """Drop all state. Tests only."""
    global _baseline, _latest, _trend_failed, _last_demand, _last_error
    with _lock:
        _baseline = None
        _latest = None
        _trend.reset()
        _trend_failed = False
        _last_demand = 0.0
        _last_error = None


def private_ip() -> Optional[str]:
    """This PC's private IPv4 address, or ``None`` when it cannot be established.

    A UDP ``connect`` sends no packet: it only makes the OS pick the interface
    it would route through, whose address ``getsockname`` then reports. An
    address outside the private ranges (or a loopback, link-local or
    unspecified one) is not what a second device could use, so it reads as
    unknown rather than as an address.
    """
    if fake_machine.enabled():
        return fake_machine.PRIVATE_IP
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
            probe.connect(("10.255.255.255", 9))
            address = probe.getsockname()[0]
        parsed = ipaddress.ip_address(address)
    except (OSError, ValueError) as exc:
        breadcrumbs.info("ℹ️ private ip not established: %s", exc)
        return None
    if not parsed.is_private or parsed.is_loopback or parsed.is_link_local or parsed.is_unspecified:
        return None
    return address

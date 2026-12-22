"""What the PC looked like when the webapp stopped answering.

The tray calls :func:`capture` just before it restarts the webapp, and again when a
restart did not help. Every fact is read on its own: one that cannot be read is
``unknown`` (or ``None`` for a number) and never costs the others, and the whole
capture is bounded, since the restart waits for it.
"""

from __future__ import annotations

import logging
import socket
import time
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Callable, Dict, List, Optional, Tuple

import psutil
import requests

from src.clients import _loopback_http
from src.clients.session import base_url
from src.diagnostics import listener_pids
from src.monitoring import heal_incidents, network_check, webapp_stderr
from src.monitoring.failure_cause import BUSY_PERCENT, UNKNOWN, duration

logger = logging.getLogger(__name__)

LOG_LINES = 20
LOG_LINE_MAX = 300
SAMPLE_S = 0.5
#: A refused loopback connect takes Windows about 2 s; under that it reads as a timeout.
CONNECT_TIMEOUT_S = 3.0
ANSWER_TIMEOUT_S = 3.0
_MB = 1024 * 1024


@dataclass(frozen=True)
class Target:
    """The webapp to look at; ``pid`` and ``exit_code`` are the tray's own child's, if it has one."""

    host: str
    port: int
    base_url: str
    pid: Optional[int]
    exit_code: Optional[int]
    session_host_port: int
    #: A host this PC normally resolves; only used to see whether DNS answers.
    known_host: str = ""


def _cpu_times() -> Tuple[float, float]:
    """(busy, total) CPU seconds across every core."""
    times = psutil.cpu_times()
    total = sum(times)
    return total - times.idle, total


class CpuTrail:
    """How long the PC has been busy, from one reading per failed probe."""

    def __init__(self, read: Callable[[], Tuple[float, float]] = _cpu_times,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self._read = read
        self._clock = clock
        self.reset()

    def reset(self) -> None:
        self._last: Optional[Tuple[float, float, float]] = None
        self._busy_since: Optional[float] = None

    def note(self) -> None:
        try:
            busy, total = self._read()
        except (psutil.Error, OSError):
            self.reset()
            return
        now, last = self._clock(), self._last
        self._last = (now, busy, total)
        if last is None or total <= last[2]:
            return
        if 100 * (busy - last[1]) / (total - last[2]) < BUSY_PERCENT:
            self._busy_since = None
        elif self._busy_since is None:
            self._busy_since = last[0]

    def busy_for_s(self) -> float:
        return 0.0 if self._busy_since is None else self._clock() - self._busy_since


def _tree(pid: int) -> List[psutil.Process]:
    """The process and its children: a venv's python.exe only starts the real interpreter."""
    root = psutil.Process(pid)
    return [root, *root.children(recursive=True)]


def _cpu_seconds(processes: List[psutil.Process]) -> float:
    spent = 0.0
    for process in processes:
        try:
            times = process.cpu_times()
        except psutil.Error:
            continue
        spent += times.user + times.system
    return spent


def _sizes(processes: List[psutil.Process]) -> Dict[str, int]:
    """Memory, threads and handles summed over ``processes``."""
    memory = threads = handles = 0
    for process in processes:
        try:
            with process.oneshot():
                memory += process.memory_info().rss
                threads += process.num_threads()
                handles += process.num_handles() if hasattr(process, "num_handles") else process.num_fds()
        except psutil.Error:
            continue
    return {"memory_mb": memory // _MB, "threads": threads, "handles": handles}


def _load(target: Target, busy_for_s: float) -> Dict[str, Any]:
    """The machine and the webapp process, sampled over the same half second."""
    process: Dict[str, Any] = {"state": UNKNOWN, "pid": target.pid, "exit_code": target.exit_code}
    pid = target.pid
    if target.exit_code is not None:
        process["state"] = "exited"
    elif pid is None:
        owners = listener_pids(target.port)
        pid = owners[0] if owners else None
        process["pid"] = pid
    processes: List[psutil.Process] = []
    if pid is not None and target.exit_code is None:
        try:
            processes = _tree(pid)
            process["state"] = "alive"
        except psutil.NoSuchProcess:
            process["state"] = "exited"
        except psutil.Error:
            pass
    busy, total = _cpu_times()
    spent, began = _cpu_seconds(processes), time.monotonic()
    time.sleep(SAMPLE_S)
    busy_after, total_after = _cpu_times()
    elapsed = time.monotonic() - began
    if processes:
        process["cpu_percent"] = round(100 * max(0.0, _cpu_seconds(processes) - spent) / elapsed)
        process.update(_sizes(processes))
    memory = psutil.virtual_memory()
    machine = {
        "cpu_percent": (round(100 * (busy_after - busy) / (total_after - total), 1)
                        if total_after > total else None),
        "busy_for_s": round(busy_for_s),
        "free_mb": memory.available // _MB, "total_mb": memory.total // _MB,
        "free_percent": round(100 * memory.available / memory.total, 1),
    }
    return {"machine": machine, "process": process}


def _port(target: Target) -> Dict[str, Any]:
    """Whether the port accepts a connection, and whether ``/api/version`` answers behind it."""
    try:
        socket.create_connection((target.host, target.port), timeout=CONNECT_TIMEOUT_S).close()
    except ConnectionRefusedError:
        return {"port": "refused", "version": {"state": "no answer", "why": "port refused"}}
    except TimeoutError:
        return {"port": "no answer", "version": {"state": "no answer", "why": "port not accepting"}}
    began = time.monotonic()
    state, why = _get(target.base_url + "/api/version")[:2]
    version = {"state": state, "why": why, "ms": round(1000 * (time.monotonic() - began))}
    return {"port": "accepted", "version": version}


def _get(url: str) -> Tuple[str, str, Any]:
    """(``answered`` | ``no answer``, the status or error type, the JSON body if any) of a loopback GET."""
    try:
        # A PC's proxy setting must not stand between this process and its own loopback.
        # security-exempt: a GET of this PC's own webapp or session-host, with no credential.
        reply = _loopback_http.pooled_request("GET", url, timeout=ANSWER_TIMEOUT_S, verify=False,
                                              proxies={"http": None, "https": None})
    except requests.RequestException as exc:
        return "no answer", type(exc).__name__, None
    try:
        body = reply.json()
    except ValueError:
        body = None
    return "answered", f"HTTP {reply.status_code}", body


def _session_host(target: Target) -> Dict[str, Any]:
    state, why, body = _get(base_url(target.session_host_port) + "/healthz")
    build = body.get("git_sha") if isinstance(body, dict) else None
    return {"session_host": {"state": state, "why": why, "build": str(build or UNKNOWN)}}


def _log_tail(redact: Callable[[str], str]) -> List[str]:
    """The webapp's last output lines, thread stacks left out; the previous run's when it wrote none."""
    for path in (webapp_stderr.LOG_PATH, webapp_stderr.previous_path(webapp_stderr.LOG_PATH)):
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except FileNotFoundError:
            continue
        # Redacted whole: a secret may span lines.
        lines = [line for line in redact(text).splitlines()
                 if line.strip() and not heal_incidents.is_stack_line(line)]
        if lines:
            return [line[:LOG_LINE_MAX] for line in lines[-LOG_LINES:]]
    return []


def capture(target: Target, *, since: datetime, busy_for_s: float,
            redact: Callable[[str], str]) -> Dict[str, Any]:
    """The evidence now. ``since`` is when the webapp stopped answering: an older stall is not its cause."""
    evidence: Dict[str, Any] = {"at": datetime.now().astimezone().isoformat(timespec="seconds")}
    for name, read in (
        ("log", lambda: {"log": _log_tail(redact)}),
        ("stall", lambda: {"stall": heal_incidents.last_stall_frame(since)}),
        ("load", lambda: _load(target, busy_for_s)),
        ("port", lambda: _port(target)),
        ("session-host", lambda: _session_host(target)),
        ("network", lambda: {"network": network_check.check(target.known_host)}),
    ):
        try:
            evidence.update(read())
        except Exception as exc:  # noqa: BLE001 -- what cannot be read stays absent, which reads as unknown
            logger.warning(f"⚠️ {name} not read for the restart's evidence: {type(exc).__name__}: {exc}")
    return evidence


def _known(value: Any, unit: str = "") -> str:
    return UNKNOWN if value is None else f"{value}{unit}"


def lines(evidence: Dict[str, Any]) -> List[str]:
    """One bundle as the saved diagnostics file shows it."""
    machine, process, version, host, network = (
        evidence.get(name) or {} for name in ("machine", "process", "version", "session_host", "network"))
    busy_for = machine.get("busy_for_s")
    log = evidence.get("log")
    code = process.get("exit_code")
    return [
        f"PC: CPU {_known(machine.get('cpu_percent'), '%')}"
        + (f" (busy for {duration(busy_for)})" if busy_for else "")
        + f", memory free {_known(machine.get('free_mb'), ' MB')} of {_known(machine.get('total_mb'), ' MB')}",
        f"webapp process: {process.get('state') or UNKNOWN}, pid {_known(process.get('pid'))}"
        + ("" if code is None else f", exit code {code}")
        + f", CPU {_known(process.get('cpu_percent'), '%')} of one core"
        + f", memory {_known(process.get('memory_mb'), ' MB')}"
        + f", threads {_known(process.get('threads'))}, handles {_known(process.get('handles'))}",
        f"port: {evidence.get('port') or UNKNOWN}",
        f"/api/version: {version.get('state') or UNKNOWN} ({_known(version.get('why'))}, {_known(version.get('ms'), ' ms')})",
        f"stuck in: {evidence.get('stall') or 'no stall dump from this failure'}",
        f"session-host: {host.get('state') or UNKNOWN} ({_known(host.get('why'))}), build {_known(host.get('build'))}",
        f"network: {network.get('state') or UNKNOWN} (gateway {_known(network.get('gateway'))}, "
        f"DNS {_known(network.get('dns'))}, VPN {_known(network.get('vpn'))}, proxy {_known(network.get('proxy'))})",
        "webapp output: " + ("unknown" if log is None else f"last {len(log)} lines"),
        *(f"  {line}" for line in log or []),
    ]

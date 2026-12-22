"""The likely cause of a webapp that stopped answering, in one plain line.

Reads one evidence bundle of :mod:`src.monitoring.failure_evidence` and touches nothing
else. A fact that was not read never counts for or against a cause: when what is left
does not settle it, the cause is ``unknown`` and the line says what is missing.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, List

EXITED = "exited"
PC_BUSY = "pc-busy"
LOW_MEMORY = "low-memory"
STUCK = "stuck"
PORT_REFUSED = "port-refused"
SLOW = "slow"
NETWORK_DOWN = "network-down"
UNKNOWN = "unknown"

BUSY_PERCENT = 90.0
LOW_FREE_PERCENT = 4.0
#: The watchdog's own limit for an answer: slower than this counts as not answering.
SLOW_MS = 1000


@dataclass(frozen=True)
class Cause:
    code: str
    text: str


def duration(seconds: float) -> str:
    return f"{seconds:.0f}s" if seconds < 90 else f"{seconds / 60:.0f} min"


def _part(evidence: Dict[str, Any], name: str) -> Dict[str, Any]:
    value = evidence.get(name)
    return value if isinstance(value, dict) else {}


def _pc_load(evidence: Dict[str, Any]) -> List[Cause]:
    """What the PC itself is short of."""
    machine = _part(evidence, "machine")
    found: List[Cause] = []
    cpu, free = machine.get("cpu_percent"), machine.get("free_percent")
    if cpu is not None and cpu >= BUSY_PERCENT:
        busy_for = machine.get("busy_for_s") or 0
        lasted = f" for {duration(busy_for)}" if busy_for else ""
        found.append(Cause(PC_BUSY, f"PC busy: CPU {cpu:.0f}%{lasted}"))
    if free is not None and free <= LOW_FREE_PERCENT:
        found.append(Cause(LOW_MEMORY, f"PC low on memory: {free:.0f}% free"))
    return found


def _exited(evidence: Dict[str, Any]) -> str:
    code = _part(evidence, "process").get("exit_code")
    return "webapp process exited" + ("" if code is None else f" (code {code})")


def _slow(version: Dict[str, Any]) -> bool:
    return version.get("state") == "answered" and (version.get("ms") or 0) > SLOW_MS


def _unsettled(evidence: Dict[str, Any]) -> Cause:
    process, port = _part(evidence, "process").get("state"), evidence.get("port")
    version = _part(evidence, "version")
    if version.get("state") == "answered":
        return Cause(UNKNOWN, "Cause unknown: it answered when checked")
    if process == "alive" and port == "accepted":
        return Cause(UNKNOWN, "Cause unknown: process alive, no answer")
    missing = [name for name, state in (("process", process), ("port", port)) if state in (None, "unknown")]
    return Cause(UNKNOWN, f"Cause unknown: {' and '.join(missing) or 'port'} not readable")


def classify(evidence: Dict[str, Any]) -> Cause:
    """The first cause the evidence supports, the most direct one first."""
    process, port = _part(evidence, "process").get("state"), evidence.get("port")
    if process == "exited":
        taken = "; its port is held by another process" if port == "accepted" else ""
        return Cause(EXITED, _exited(evidence).capitalize() + taken)
    load = _pc_load(evidence)
    if load:
        return load[0]
    stall = evidence.get("stall")
    if stall:
        return Cause(STUCK, f"Process alive, stuck in {stall}" if process == "alive" else f"Stuck in {stall}")
    if port == "refused":
        return Cause(PORT_REFUSED, "Port refused: " + (
            "process alive, not listening" if process == "alive" else "no webapp process seen"))
    version = _part(evidence, "version")
    if _slow(version):
        return Cause(SLOW, f"Too slow: it answered in {version['ms'] / 1000:.1f}s")
    if _part(evidence, "network").get("state") == "down":
        return Cause(NETWORK_DOWN, "Network down")
    return _unsettled(evidence)


def still_failing(evidence: Dict[str, Any]) -> str:
    """Every part that is failing in ``evidence``: process, port, PC load, network."""
    parts: List[str] = []
    process, port = _part(evidence, "process").get("state"), evidence.get("port")
    version = _part(evidence, "version")
    if process == "exited":
        parts.append(_exited(evidence))
    if port == "refused":
        parts.append("port refused")
    elif port == "no answer":
        parts.append("port not accepting")
    elif port == "accepted" and version.get("state") == "no answer":
        parts.append("port open, no answer")
    elif _slow(version):
        parts.append("too slow to answer")
    parts += [cause.text for cause in _pc_load(evidence)]
    if _part(evidence, "network").get("state") == "down":
        parts.append("network down")
    return ", ".join(parts) or "unknown"

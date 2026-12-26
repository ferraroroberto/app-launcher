"""The Test action for a gate host: one non-interactive SSH round trip.

Three answers, never folded together: ``reachable`` (the host ran the check,
with any tool it lacks named), ``unreachable`` (ssh could not log in) and
``unknown`` (no answer either way). The destination is never put in a returned
detail or a log line.
"""

from __future__ import annotations

import logging
import os
import subprocess
from pathlib import Path
from typing import Dict

from src.subprocess_flags import NO_WINDOW

logger = logging.getLogger(__name__)

CONNECT_TIMEOUT_S = 8
RUN_TIMEOUT_S = 25
_SSH_FAILED = 255
_DONE = "GATE-PROBE=done"
# Plain POSIX sh: the hosts are macOS or Linux.
_REMOTE = (
    "for t in git python3; do command -v $t >/dev/null 2>&1 || echo MISSING=$t; done; "
    f"echo {_DONE}"
)


def _ssh_exe() -> str:
    """Windows' own OpenSSH where present: an MSYS ssh on PATH reads other keys."""
    root = os.environ.get("SystemRoot")
    native = Path(root) / "System32" / "OpenSSH" / "ssh.exe" if root else None
    return str(native) if native and native.is_file() else "ssh"


def gate_result(result: str, detail: str) -> Dict[str, str]:
    return {"result": result, "detail": detail}


def probe_gate_host(destination: str) -> Dict[str, str]:
    """``{result, detail}`` for one host."""
    argv = [_ssh_exe(), "-o", "BatchMode=yes", "-o", f"ConnectTimeout={CONNECT_TIMEOUT_S}",
            destination, _REMOTE]
    try:
        done = subprocess.run(
            argv, capture_output=True, text=True, encoding="utf-8", errors="replace",
            stdin=subprocess.DEVNULL, timeout=RUN_TIMEOUT_S, creationflags=NO_WINDOW,
        )
    except subprocess.TimeoutExpired:
        return gate_result("unknown", f"no answer within {RUN_TIMEOUT_S} seconds")
    except OSError as exc:
        logger.warning("⚠️ gate host test could not start ssh: %s", type(exc).__name__)
        return gate_result("unknown", "ssh could not be started on this PC")
    if done.returncode == _SSH_FAILED:
        if "Permission denied" in done.stderr:
            return gate_result("unreachable", "the host refused the SSH key")
        if "Host key verification failed" in done.stderr:
            return gate_result("unreachable", "the host key is not trusted on this PC yet")
        return gate_result("unreachable", "no SSH connection")
    lines = done.stdout.split()
    if done.returncode != 0 or _DONE not in lines:
        return gate_result("unknown", "the host answered, but the check did not finish")
    missing = [line.partition("=")[2] for line in lines if line.startswith("MISSING=")]
    if missing:
        return gate_result("reachable", "missing " + " and ".join(missing))
    return gate_result("reachable", "git and python3 found")

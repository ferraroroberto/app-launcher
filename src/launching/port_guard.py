"""Refuse to start a standalone webapp on a port something already listens on.

Hypercorn and uvicorn bind with address reuse, and on Windows that lets a second process bind and
listen on a port that is already in use instead of failing the way it would on Linux. A launcher
started from a second checkout (a lane's worktree) therefore shares the live app's port and
requests reach either build. ``scripts/webapp.bat`` runs this before it starts the server, so a
busy port stops the start with an exit code and a message naming the port and the holder.

The tray never goes through here: its manager adopts a webapp already listening and refuses one
from another checkout (``app.webapp.manager``), and ``tray.bat --restart`` frees the port before
its respawn.

    python -m src.launching.port_guard --port P

Exit 0: the port is free, or the scan could not establish who listens and a loopback connect was
refused (said as ``NOT CONFIRMED`` rather than ``free``). Exit 1: a listener holds the port.
"""

from __future__ import annotations

import argparse
import socket
import sys
from pathlib import Path
from typing import Optional

from src.launching.process_checkout import FOREIGN, OURS, port_owner

_REPO_ROOT = Path(__file__).resolve().parent.parent.parent
# A loopback connect to a bound port completes at once, so this only bounds a filtered one.
_CONNECT_TIMEOUT_S = 1.0


def _accepts_connection(port: int) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=_CONNECT_TIMEOUT_S):
            return True
    except OSError:
        return False


def check_port_free(port: int, root: Path = _REPO_ROOT) -> tuple[int, str]:
    """The exit code and the one-line message for starting a webapp on ``port`` from ``root``."""
    holder = port_owner(port, root)
    if holder.pids:
        pids = ", ".join(str(pid) for pid in holder.pids)
        whose = {OURS: "this checkout", FOREIGN: "another checkout"}.get(holder.state, "a checkout that could not be read")
        where = f" ({whose}: {holder.checkout})" if holder.checkout else f" ({whose})"
        return 1, (
            f"❌ port {port} is already in use by pid {pids}{where}. "
            "A second server on it would share the port with that one. Stop it, or change webapp.port."
        )
    if not holder.listening:
        return 0, f"✅ port {port} is free"
    # The scan was refused or named no owner, which does not say the port is free.
    if _accepts_connection(port):
        return 1, f"❌ port {port} accepts connections and its holder could not be read ({holder.detail})."
    return 0, f"⚠️ port {port} NOT CONFIRMED free: {holder.detail}, but nothing accepted a loopback connect"


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m src.launching.port_guard", description=__doc__)
    parser.add_argument("--port", type=int, required=True)
    args = parser.parse_args(argv)
    code, message = check_port_free(args.port)
    sys.stderr.write(message + "\n")
    return code


if __name__ == "__main__":
    sys.exit(main())

"""Runtime diagnostics — port-owner introspection.

Pure data (no UI imports). Answers "who is actually serving on port N?"
for the smart-kill panel and the port-owner endpoints. Who listens comes from
the vendored ``src/ports_scan.py``, the facts about a process from psutil.
"""

from __future__ import annotations

import logging
import os
import socket
import ssl
from dataclasses import dataclass, field
from typing import Callable, Collection, List, Optional, Tuple, Union

from src.ports_scan import Reason, ScanUnknown, scan_listeners

try:
    import psutil  # type: ignore
except ImportError:  # pragma: no cover — psutil is in requirements.txt
    psutil = None  # type: ignore

logger = logging.getLogger(__name__)


# ------------------------------------------------------------- port introspection


@dataclass
class PortOwner:
    pid: int
    port: int
    name: str = ""
    exe: str = ""
    cwd: str = ""
    cmdline: List[str] = field(default_factory=list)
    # Every local address ``port`` is bound on, by any process: a proxy on the
    # same port makes a loopback-only app reachable from another device.
    addresses: Tuple[str, ...] = ()
    # PID of the nearest ancestor that is *itself* a listed listener, or
    # ``None`` for a top-level app. Set by :func:`_assign_parents` so the
    # UI can nest a helper service (e.g. a TTS shim a hub spawned) under
    # its parent app instead of showing it as a duplicate top-level row.
    parent_pid: Optional[int] = None

    def cmdline_str(self) -> str:
        return " ".join(self.cmdline) if self.cmdline else ""


def listener_pids(port: int, addresses: Optional[Collection[str]] = None) -> Optional[List[int]]:
    """Every PID LISTENing on ``port``, this process included.

    ``addresses`` counts only listeners bound to one of those local addresses.

    ``None`` means the answer could not be established (the scan was refused,
    failed or named no owner), which is not the same as ``[]`` (nobody listens).
    """
    result = scan_listeners(port=port)
    if isinstance(result, ScanUnknown):
        return None
    matching = [
        item for item in result if addresses is None or _bound_to(item.address, addresses)
    ]
    pids = sorted({item.pid for item in matching if item.pid})
    return None if matching and not pids else pids


def listener_addresses(port: int) -> Optional[Tuple[str, ...]]:
    """Every local address ``port`` is bound on, as the system prints them.

    ``None`` means the scan could not establish it, which is not ``()``.
    """
    result = scan_listeners(port=port)
    if isinstance(result, ScanUnknown):
        return None
    return tuple(sorted({item.address for item in result}))


def _bare_ip(address: str) -> str:
    """A scanned address without the brackets and zone the system prints around it."""
    return address.split("%")[0].strip("[]")


def _bound_to(address: str, addresses: Collection[str]) -> bool:
    """Whether a scanned address is one of ``addresses``; ``*`` is both wildcards."""
    # probe-fake-exempt: this change only adds a review comment; the probe reads and returns the same values
    # security-exempt: reads a scanned listener address, binds nothing
    ips = ("0.0.0.0", "::") if address == "*" else (_bare_ip(address),)
    return any(ip in addresses for ip in ips)


def listening_port_for_pid_tree(root_pid: int) -> Optional[int]:
    """Return the first port any process in ``root_pid``'s tree LISTENs on.

    Walks ``root_pid`` itself plus every descendant
    (``psutil.Process.children(recursive=True)``) — a launcher-spawned bat
    is typically ``cmd.exe`` → ``cmd.exe`` wrapper → ``python.exe``, and the
    socket belongs to the leaf python. Returns ``None`` when psutil is
    unavailable, the tree is gone, or nothing in it is listening.
    """
    if psutil is None:
        return None
    try:
        root = psutil.Process(root_pid)
    except (psutil.NoSuchProcess, psutil.AccessDenied):
        return None

    procs = [root]
    try:
        procs.extend(root.children(recursive=True))
    except (psutil.NoSuchProcess, psutil.AccessDenied):
        pass

    for proc in procs:
        try:
            for conn in proc.net_connections(kind="inet"):
                if (
                    conn.status == psutil.CONN_LISTEN
                    and conn.laddr
                    and conn.laddr.port
                ):
                    return int(conn.laddr.port)
        except (psutil.AccessDenied, psutil.NoSuchProcess):
            continue
    return None


def detect_local_scheme(port: int, timeout: float = 1.0) -> str:
    """Probe loopback ``port`` and report ``"https"`` or ``"http"``.

    Apps in this ecosystem are split: the FastAPI siblings serve HTTPS,
    a default Streamlit server serves plain HTTP. We can't hard-code
    either — a wrong scheme makes the phone's browser fail the TLS
    handshake. So we attempt a TLS handshake against ``127.0.0.1:port``:
    it completing means HTTPS, failing means HTTP. Falls back to
    ``"http"`` when the port can't be reached on loopback at all.
    """
    # security-exempt: only learns whether loopback speaks TLS; no data is sent, and the siblings' certs are self-signed
    ctx = ssl._create_unverified_context()
    try:
        with socket.create_connection(
            ("127.0.0.1", port), timeout=timeout
        ) as sock:
            with ctx.wrap_socket(sock, server_hostname="127.0.0.1"):
                return "https"
    except (ssl.SSLError, OSError):
        return "http"


# Process names that count as "an app server worth offering to kill".
# Streamlit auto-increments its port past 8501, so a fixed port list
# misses every app after the first — discover by process instead.
_APP_PROC_HINTS = ("python", "pythonw", "streamlit")

# IANA dynamic/private range — anything ≥ this on loopback is an internal
# socket (pywinpty opens one per PTY spawn), not a user-launchable app.
_EPHEMERAL_PORT_MIN = 49152
_LOOPBACK_PREFIXES = ("127.", "::1")


def list_app_listeners() -> Union[List[PortOwner], ScanUnknown]:
    """Enumerate every LISTEN socket owned by an app-server-like process.

    Walks all listeners and keeps the ones whose owning process looks like
    a Streamlit / FastAPI app, so the smart-kill panel finds apps wherever
    they bound. A scan that could not read them all returns its
    ``ScanUnknown``, never an empty list.
    """
    if psutil is None:
        return ScanUnknown(Reason.UNAVAILABLE, "psutil is not available")
    result = scan_listeners()
    if isinstance(result, ScanUnknown):
        return result
    own_pid = os.getpid()
    found: dict[int, PortOwner] = {}
    bound: dict[int, set[str]] = {}
    for item in result:
        bound.setdefault(item.port, set()).add(item.address)

    for item in result:
        port = item.port
        if port in found or not item.pid or item.pid == own_pid:
            continue
        # Skip loopback ephemeral listeners — pywinpty opens one per
        # PtyProcess.spawn() and they linger after the session ends.
        if port >= _EPHEMERAL_PORT_MIN and _bare_ip(item.address).startswith(_LOOPBACK_PREFIXES):
            continue
        try:
            proc = psutil.Process(item.pid)
            pname = proc.name() or ""
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
        if not any(hint in pname.lower() for hint in _APP_PROC_HINTS):
            continue

        owner = PortOwner(
            pid=item.pid, port=port, name=pname, addresses=tuple(sorted(bound[port]))
        )
        try:
            owner.exe = proc.exe() or ""
        except (psutil.AccessDenied, FileNotFoundError):
            owner.exe = ""
        try:
            owner.cwd = proc.cwd() or ""
        except (psutil.AccessDenied, FileNotFoundError):
            owner.cwd = ""
        try:
            owner.cmdline = list(proc.cmdline() or [])
        except (psutil.AccessDenied, FileNotFoundError):
            owner.cmdline = []
        found[port] = owner

    owners = [found[p] for p in sorted(found)]
    _assign_parents(owners, _ppid_lookup())
    return owners


def _ppid_lookup() -> Callable[[int], Optional[int]]:
    """Parent-PID lookup over one snapshot of the process table.

    On Windows psutil's ``Process.ppid()`` snapshots the whole process table
    on every call, about 0.2 s on a box running a thousand processes, and the
    ancestry walk asks once per hop of every listener, so asking psutil per
    hop costs a scan dozens of snapshots. One snapshot serves the whole walk.
    A pid missing from it reads ``None``, the top of the walk.
    """
    if psutil is None:
        return lambda pid: None
    try:
        parents = dict(psutil._ppid_map())
    except (psutil.Error, OSError) as exc:
        logger.info("ℹ️ parent-pid snapshot failed (%s); listeners stay top-level", exc)
        return lambda pid: None
    return parents.get


def _assign_parents(
    owners: List[PortOwner],
    ppid_lookup: Callable[[int], Optional[int]],
) -> None:
    """Set each owner's ``parent_pid`` to its parent listener, or leave it
    ``None`` for a top-level app.

    Two signals, applied in order:

    1. **Process ancestry** — a listener whose process is a descendant of
       another listener nests under that nearest ancestor. ``ppid_lookup``
       maps a PID to its parent PID (or ``None`` at the top); it is a
       parameter so the walk is unit-testable without real processes. The
       ``seen`` guard makes a pathological cycle terminate instead of
       spinning.
    2. **Shared working directory** (fallback) — a helper a parent app
       spawned **detached** re-parents out of the parent's process tree, so
       ancestry can't see the link (e.g. local-llm-hub spawns its Orpheus
       TTS server and whisper-translate proxy detached, leaving three flat
       "Local Llm Hub" rows). For listeners *still* top-level after step 1,
       group by normalized ``cwd`` — the same app-identity signal
       :func:`misc._app_label_for_dir` already uses — and nest the
       higher-port members under the lowest-port one in each same-dir group.

    Sibling apps in separate trees and separate directories never group.
    """
    listener_pids = {o.pid for o in owners}
    for owner in owners:
        seen: set[int] = {owner.pid}
        cur = ppid_lookup(owner.pid)
        while cur is not None and cur not in seen:
            seen.add(cur)
            if cur in listener_pids:
                owner.parent_pid = cur
                break
            cur = ppid_lookup(cur)

    _group_residual_by_cwd(owners)


def _group_residual_by_cwd(owners: List[PortOwner]) -> None:
    """Nest detached helpers under their app by shared working directory.

    Only considers listeners still top-level after the ancestry pass. Within
    each group of 2+ sharing a normalized ``cwd``, the lowest-port listener is
    the parent and the rest get ``parent_pid`` set to it. Listeners with an
    empty/unknown ``cwd`` never group — that keeps unrelated processes whose
    cwd we couldn't read from collapsing into one bogus app.
    """
    groups: dict[str, List[PortOwner]] = {}
    for owner in owners:
        if owner.parent_pid is not None or not owner.cwd:
            continue
        key = os.path.normcase(os.path.normpath(owner.cwd))
        groups.setdefault(key, []).append(owner)

    for members in groups.values():
        if len(members) < 2:
            continue
        parent = min(members, key=lambda o: o.port)
        for owner in members:
            if owner is not parent:
                owner.parent_pid = parent.pid


def kill_process_tree(pid: int, grace_seconds: float = 3.0) -> List[int]:
    """Kill ``pid`` and every descendant; return the PIDs that were signalled.

    Sends ``terminate()`` to the whole tree, waits up to ``grace_seconds``
    for a clean exit, then ``kill()``s whatever is still alive.  All
    ``psutil`` exceptions are swallowed so callers can finalise their own
    state regardless of how messy the process tree turned out to be.
    A missing root process is treated as already-gone (returns ``[]``).
    """
    if psutil is None:
        return []
    try:
        root = psutil.Process(pid)
    except (psutil.NoSuchProcess, psutil.AccessDenied, ValueError):
        return []

    procs: List = [root]
    try:
        procs.extend(root.children(recursive=True))
    except (psutil.NoSuchProcess, psutil.AccessDenied):
        pass

    signalled: List[int] = []
    for proc in procs:
        try:
            proc.terminate()
            signalled.append(proc.pid)
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            pass

    try:
        _, alive = psutil.wait_procs(procs, timeout=grace_seconds)
    except psutil.Error:
        alive = procs
    for proc in alive:
        try:
            proc.kill()
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            pass

    return signalled


def is_pid_alive(
    pid: int,
    create_time_hint: Optional[float] = None,
    tolerance: float = 1.0,
) -> bool:
    """True when ``pid`` is a live process, guarded against Windows PID reuse.

    The one implementation of this check: ``src.jobs.reap`` calls it on run
    records and ``src.app_runtime._is_alive`` on spawned-app instances,
    rather than each keeping its own copy. When
    ``create_time_hint`` (an epoch float captured right after the process was
    spawned) is given, a live ``pid`` whose actual ``create_time()`` drifts
    beyond ``tolerance`` seconds from the hint is treated as a *different*
    process that reused the pid — i.e. not alive. Without a hint (records
    written before a caller started persisting one), a live pid is trusted
    as-is: reuse can't be disambiguated, so the conservative default is to
    assume it's still the original process.
    """
    if psutil is None:
        return True  # can't introspect — assume alive, don't reap blindly
    try:
        if not psutil.pid_exists(pid):
            return False
        proc = psutil.Process(pid)
        if not proc.is_running():
            return False
        if create_time_hint is None:
            return True
        try:
            create_time = proc.create_time()
        except (psutil.AccessDenied, psutil.NoSuchProcess):
            return True  # exists but unreadable — keep it
        return abs(create_time - create_time_hint) <= tolerance
    except (psutil.NoSuchProcess, psutil.AccessDenied, OSError):
        return False


def kill_pids(pids: List[int]) -> tuple[List[int], List[str]]:
    """Force-kill ``pids``. Returns ``(killed_pids, error_messages)``."""
    if psutil is None:
        return [], ["psutil not available"]
    killed: List[int] = []
    errors: List[str] = []
    for pid in pids:
        try:
            proc = psutil.Process(pid)
            proc.kill()
            try:
                proc.wait(timeout=3)
            except psutil.TimeoutExpired:
                pass
            killed.append(pid)
        except psutil.NoSuchProcess:
            killed.append(pid)
        except (psutil.AccessDenied, OSError) as exc:
            errors.append(f"PID {pid}: {exc}")
    return killed, errors

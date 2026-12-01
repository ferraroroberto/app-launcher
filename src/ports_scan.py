"""Which TCP ports have a listener, with a failed scan reported as unknown.

A port scan that is refused, times out or is only partly answered looks like an
idle machine to code that reads the rows and nothing else. :func:`scan_listeners`
returns a ``list`` only when the whole answer was read; anything else is a
:class:`ScanUnknown` with a reason. The contract is in project-scaffolding's
``docs/listener-scan.md``.

    result = scan_listeners(port=8000)
    if isinstance(result, ScanUnknown):
        ...  # not established: never "the port is free"
    elif result:
        ...  # taken; each Listener has a pid

Windows reads ``netstat -ano``. macOS and Linux read the machine-wide socket
table (``netstat`` / ``ss``), which shows every user's listeners but no owner,
then ``lsof`` for the owners, which skips other users' processes: a port in the
table with no ``lsof`` owner makes the answer partial. A socket either tool
prints with ``*`` for its port has none, so it listens on no port.

macOS 27 withholds ``netstat``'s table from a process with an ad-hoc signed
ancestor (an Actions runner, a Homebrew Python): it exits 0 and prints nothing.
``nettop`` still lists every user's sockets there, so it supplies the table then.

Vendor-verbatim: adopters copy this file byte-identical into their own
``src/`` (like ``src/pooled_http.py``). Stdlib only, so it derives the no-window
flag locally.
"""

from __future__ import annotations

import logging
import re
import subprocess
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from enum import Enum
from typing import NoReturn, Union

logger = logging.getLogger(__name__)

#: Seconds allowed to each command the scan spawns.
DEFAULT_TIMEOUT_S = 10.0

_NO_WINDOW = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0

_WINDOWS_COMMAND = ("netstat", "-ano")
_TABLE_COMMANDS = {"darwin": ("netstat", "-an", "-p", "tcp"), "linux": ("ss", "-ltn")}
_OWNER_COMMAND = ("lsof", "-nP", "-iTCP", "-sTCP:LISTEN", "-F", "pn")
# macOS only, for when netstat prints nothing: one sample, numeric, the state column alone.
_NETTOP_COMMAND = ("nettop", "-L", "1", "-n", "-m", "tcp", "-J", "state")
_NETTOP_HEADER = ",state,"

# The foreign address of a listening row. Windows translates the state column
# (and some translations hold a space), so the state word is never read.
_UNCONNECTED = frozenset({"0.0.0.0:0", "[::]:0"})
_REFUSAL_WORDS = ("access is denied", "permission denied", "operation not permitted")


class Reason(str, Enum):  # noqa: UP042 -- StrEnum needs 3.11; the floor is 3.9
    """Why a scan could not establish the answer."""

    REFUSED = "refused"  # the system denied the scan
    TIMEOUT = "timeout"  # a command did not answer in time
    UNAVAILABLE = "unavailable"  # a command could not be started
    FAILED = "failed"  # a command exited non-zero, or the platform has no scan
    UNPARSEABLE = "unparseable"  # the output is not a socket listing
    PARTIAL = "partial"  # only some of the listeners could be read


@dataclass(frozen=True)
class Listener:
    """One listening TCP socket. ``address`` is as the system prints it (``0.0.0.0``, ``[::]``, ``*``)."""

    address: str
    port: int
    pid: int


@dataclass(frozen=True)
class ScanUnknown:
    """The scan did not establish who listens.

    It has no truth value: ``if not result`` would read it as "nothing listens"
    and ``if result`` as "something does", so both raise.
    """

    reason: Reason
    detail: str

    def __bool__(self) -> NoReturn:
        raise TypeError("an unknown listener scan has no truth value; test isinstance(result, ScanUnknown)")


ScanResult = Union["list[Listener]", ScanUnknown]  # noqa: UP007 -- evaluated at import; 3.9 has no `X | Y`
Runner = Callable[[Sequence[str], float], "subprocess.CompletedProcess[str]"]


def run_command(argv: Sequence[str], timeout: float) -> subprocess.CompletedProcess[str]:
    """The real runner: no console window, bounded, never raises on a non-zero exit."""
    return subprocess.run(
        list(argv),
        capture_output=True,
        # Windows console tools write the OEM code page, whatever PYTHONUTF8 says.
        encoding="oem" if sys.platform == "win32" else "utf-8",
        errors="replace",
        timeout=timeout,
        check=False,
        creationflags=_NO_WINDOW,
    )


class _ScanError(Exception):
    def __init__(self, reason: Reason, detail: str) -> None:
        super().__init__(detail)
        self.reason = reason
        self.detail = detail


def _run(runner: Runner, argv: Sequence[str], timeout: float) -> subprocess.CompletedProcess[str]:
    try:
        return runner(argv, timeout)
    except subprocess.TimeoutExpired as exc:
        raise _ScanError(Reason.TIMEOUT, f"{argv[0]} gave no answer in {timeout:g}s") from exc
    except PermissionError as exc:
        raise _ScanError(Reason.REFUSED, f"{argv[0]} was refused: {exc}") from exc
    except OSError as exc:
        raise _ScanError(Reason.UNAVAILABLE, f"{argv[0]} could not start: {exc}") from exc


def _exit_error(name: str, proc: subprocess.CompletedProcess[str], rows: int) -> _ScanError:
    message = (proc.stderr or "").strip() or (proc.stdout or "").strip()
    first = message.splitlines()[0][:200] if message else "no message"
    detail = f"{name} exited {proc.returncode}: {first}"
    if rows:
        return _ScanError(Reason.PARTIAL, f"{detail} (after {rows} listener row(s))")
    if any(word in message.lower() for word in _REFUSAL_WORDS):
        return _ScanError(Reason.REFUSED, detail)
    return _ScanError(Reason.FAILED, detail)


def _shape(text: str) -> str:
    """A row with its digits and letters masked: its layout is diagnosable, its addresses are not logged."""
    return re.sub(r"[A-Za-z]", "a", re.sub(r"\d", "9", " ".join(text.split())))[:80]


def _account(proc: subprocess.CompletedProcess[str]) -> str:
    """What a command that printed no listing gave back, so the log alone can diagnose it."""
    lines = (proc.stdout or "").strip().splitlines()
    message = (proc.stderr or "").strip().splitlines()
    first = f", first: {_shape(lines[0])}" if lines else ""
    return f"exit {proc.returncode}, {len(lines)} line(s){first}, stderr: {message[0][:200] if message else 'none'}"


def _check_rows(
    name: str, proc: subprocess.CompletedProcess[str], good: int, bad: list[str], header: bool
) -> None:
    """``bad`` holds the shape of each row that could not be read."""
    if bad:
        reason = Reason.PARTIAL if good else Reason.UNPARSEABLE
        detail = f"{name}: {len(bad)} row(s) could not be read, {good} could; first unreadable: {bad[0]}"
        raise _ScanError(reason, detail)
    if not good and not header:
        raise _ScanError(Reason.UNPARSEABLE, f"{name} printed no socket listing ({_account(proc)})")


def _split_port(local: str, separator: str) -> tuple[str, int] | None:
    address, found, port = local.rpartition(separator)
    if not found or not address or not port.isdigit() or not 0 < int(port) <= 65535:
        return None
    return address, int(port)


def _scan_windows(runner: Runner, timeout: float, port: int | None) -> list[Listener]:
    proc = _run(runner, _WINDOWS_COMMAND, timeout)
    found: list[Listener] = []
    bad: list[str] = []
    good = 0
    header = False
    for line in (proc.stdout or "").splitlines():
        parts = line.split()
        if not parts:
            continue
        header = header or parts[0] == "Proto"
        if parts[0] != "TCP":
            continue
        local = _split_port(parts[1], ":") if len(parts) >= 4 else None
        if local is None or not parts[-1].isdigit():
            bad.append(_shape(line))
            continue
        good += 1
        if parts[2] in _UNCONNECTED:
            found.append(Listener(local[0], local[1], int(parts[-1])))
    if proc.returncode != 0:
        raise _exit_error("netstat", proc, len(found))
    _check_rows("netstat", proc, good, bad, header)
    return [item for item in found if port is None or item.port == port]


def _nettop_ports(runner: Runner, timeout: float) -> set[int]:
    """The macOS socket table as ``nettop`` prints it, owners unread.

    A ``<process>.<pid>,,`` line per process, then its sockets, such as
    ``tcp4 127.0.0.1:80<->*:*,Listen,`` and ``tcp6 ::1.80<->*.*,Listen,``.
    """
    proc = _run(runner, _NETTOP_COMMAND, timeout)
    lines = (proc.stdout or "").splitlines()
    ports: set[int] = set()
    bad: list[str] = []
    good = 0
    sockets = False
    for line in lines:
        if not re.match(r"tcp\d+ ", line):
            continue
        sockets = True
        family, row = line.split(" ", 1)
        fields = row.split(",")
        whole = len(fields) > 1  # a row cut before its state column is unreadable
        if whole and fields[1] != "Listen":
            continue
        separator = ":" if family == "tcp4" else "."
        end = fields[0].partition("<->")[0]
        if whole and end.endswith(f"{separator}*"):
            continue  # no port, so it listens on none
        local = _split_port(end, separator) if whole else None
        if local is None:
            bad.append(_shape(line))
            continue
        good += 1
        ports.add(local[1])
    if proc.returncode != 0:
        raise _exit_error("nettop", proc, good)
    # "Nothing listens" needs proof the table was read: the expected columns and at least one socket.
    _check_rows("nettop", proc, good, bad, header=sockets and lines[0] == _NETTOP_HEADER)
    return ports


def _table_ports(runner: Runner, platform: str, timeout: float) -> set[int]:
    """Every listening port on the machine, owners unnamed."""
    argv = _TABLE_COMMANDS[platform]
    proc = _run(runner, argv, timeout)
    if platform == "darwin" and proc.returncode == 0 and not (proc.stdout or "").strip():
        try:
            return _nettop_ports(runner, timeout)
        except _ScanError as exc:
            raise _ScanError(exc.reason, f"netstat printed nothing ({_account(proc)}); {exc.detail}") from exc
    separator = "." if platform == "darwin" else ":"
    ports: set[int] = set()
    bad: list[str] = []
    good = 0
    header = False
    for line in (proc.stdout or "").splitlines():
        parts = line.split()
        if not parts:
            continue
        header = header or parts[0] in ("Proto", "State")
        if "LISTEN" not in parts:
            continue
        if len(parts) >= 5 and parts[3].endswith(f"{separator}*"):
            continue  # no port, so it listens on none
        local = _split_port(parts[3], separator) if len(parts) >= 5 else None
        if local is None:
            bad.append(_shape(line))
            continue
        good += 1
        ports.add(local[1])
    if proc.returncode != 0:
        raise _exit_error(argv[0], proc, good)
    _check_rows(argv[0], proc, good, bad, header)
    return ports


def _owned_listeners(runner: Runner, timeout: float) -> list[Listener]:
    """The listeners ``lsof`` can name an owner for; completeness is the caller's check."""
    proc = _run(runner, _OWNER_COMMAND, timeout)
    found: list[Listener] = []
    bad: list[str] = []
    pid: int | None = None
    for line in (proc.stdout or "").splitlines():
        tag, value = line[:1], line[1:]
        if tag == "p" and value.isdigit():
            pid = int(value)
        elif tag == "n" and pid is not None and (local := _split_port(value, ":")) is not None:
            found.append(Listener(local[0], local[1], pid))
        elif tag == "n" and pid is not None and value.endswith(":*"):
            continue  # no port, so it listens on none
        elif tag != "f":
            bad.append(tag + _shape(value))
    # lsof exits 1 both when nothing matches and when it could not read some
    # processes, so 1 passes here and the socket table decides what is missing.
    if proc.returncode not in (0, 1):
        raise _exit_error("lsof", proc, len(found))
    _check_rows("lsof", proc, len(found), bad, header=True)  # an empty answer is judged against the table
    if not found and any(word in (proc.stderr or "").lower() for word in _REFUSAL_WORDS):
        raise _ScanError(Reason.REFUSED, "lsof was refused the process list")
    return found


def _scan_posix(runner: Runner, platform: str, timeout: float, port: int | None) -> list[Listener]:
    ports = _table_ports(runner, platform, timeout)
    if port is not None:
        ports &= {port}
    if not ports:
        return []  # the table is machine-wide, so there is no owner to ask for
    found = [item for item in _owned_listeners(runner, timeout) if port is None or item.port == port]
    hidden = sorted(ports - {item.port for item in found})
    if hidden:
        listed = ", ".join(str(item) for item in hidden[:10])
        raise _ScanError(Reason.PARTIAL, f"{len(hidden)} listening port(s) with no visible owner: {listed}")
    return found


def scan_listeners(
    port: int | None = None,
    *,
    timeout: float = DEFAULT_TIMEOUT_S,
    runner: Runner = run_command,
    platform: str | None = None,
) -> ScanResult:
    """The TCP listeners on this machine, or on ``port`` alone.

    A ``list`` (empty: nothing listens) means the whole answer was read.
    Anything else is a :class:`ScanUnknown`, logged at info level. ``timeout``
    applies to each command; ``runner`` and ``platform`` (a ``sys.platform``
    value) are the seams a test fakes the scanner through.
    """
    platform = platform or sys.platform
    try:
        if platform == "win32":
            return _scan_windows(runner, timeout, port)
        if platform in _TABLE_COMMANDS:
            return _scan_posix(runner, platform, timeout, port)
        raise _ScanError(Reason.FAILED, f"no listener scan for platform {platform}")
    except _ScanError as exc:
        scope = "all ports" if port is None else f"port {port}"
        logger.info("ℹ️ listener scan unknown for %s (%s): %s", scope, exc.reason.value, exc.detail)
        return ScanUnknown(exc.reason, exc.detail)


__all__ = [
    "DEFAULT_TIMEOUT_S",
    "Listener",
    "Reason",
    "Runner",
    "ScanResult",
    "ScanUnknown",
    "run_command",
    "scan_listeners",
]

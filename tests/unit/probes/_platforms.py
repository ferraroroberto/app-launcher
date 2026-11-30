"""What Windows, macOS and Linux answer a process or listener probe, as a stand-in ``psutil``.

The gate runs on Windows only, so these shapes are how a probe's macOS and Linux behaviour is
seen before the Mac nightly: where the interpreter's image really is (a macOS framework Python
re-executes itself out of the venv), whether the machine-wide socket scan is allowed (macOS
refuses it to a non-root user), whether a listener's owner is named (Linux hides another user's
pid), and the errno a refused loopback connect carries. All names and paths are invented.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any, Dict, FrozenSet, List, Optional, Sequence, Tuple

import psutil

from src.ports_scan import ScanResult, scan_listeners


@dataclass(frozen=True)
class Platform:
    sys_platform: str
    python_name: str
    python_exe: str
    agent_name: str
    server_name: str
    refused_errno: int
    #: ``False`` where a non-root user is refused the machine-wide socket table.
    scan_allowed: bool = True


WINDOWS = Platform(
    sys_platform="win32",
    python_name="python.exe",
    python_exe=r"X:\proj\.venv\Scripts\python.exe",
    agent_name="claude.exe",
    server_name="bun.exe",
    refused_errno=10061,
)
MACOS = Platform(
    sys_platform="darwin",
    python_name="Python",
    python_exe="/opt/py/Python.framework/Versions/3.14/Resources/Python.app/Contents/MacOS/Python",
    agent_name="claude",
    server_name="bun",
    refused_errno=61,
    scan_allowed=False,
)
LINUX = Platform(
    sys_platform="linux",
    python_name="python",
    python_exe="/usr/bin/python3.12",
    agent_name="claude",
    server_name="bun",
    refused_errno=111,
)
PLATFORMS = (WINDOWS, MACOS, LINUX)
PLATFORM_IDS = tuple(p.sys_platform for p in PLATFORMS)


@dataclass
class Proc:
    """One process of a fake machine. A name in ``denied`` raises ``AccessDenied`` when read."""

    pid: int
    name_: str = "other"
    exe_: str = ""
    cmdline_: Sequence[str] = ()
    cwd_: str = ""
    ppid_: int = 1
    create_time_: float = 1000.0
    listens: Sequence[Tuple[str, int]] = ()
    denied: FrozenSet[str] = frozenset()
    zombie: bool = False
    rss: int = 0
    cpu: float = 0.0
    #: Linux names no owner for another user's socket in the machine-wide table.
    owner_hidden: bool = False
    machine: Optional["Machine"] = None
    info: Dict[str, Any] = field(default_factory=dict)

    def _read(self, what: str, value: Any) -> Any:
        if self.zombie and what not in ("name", "ppid", "create_time"):
            raise psutil.ZombieProcess(self.pid)
        if what in self.denied:
            raise psutil.AccessDenied(self.pid)
        return value

    def name(self) -> str:
        return self._read("name", self.name_)

    def exe(self) -> str:
        return self._read("exe", self.exe_)

    def cmdline(self) -> List[str]:
        return self._read("cmdline", list(self.cmdline_))

    def cwd(self) -> str:
        return self._read("cwd", self.cwd_)

    def ppid(self) -> int:
        return self._read("ppid", self.ppid_)

    def create_time(self) -> float:
        return self._read("create_time", self.create_time_)

    def net_connections(self, kind: str = "inet") -> list:
        return self._read("net_connections", [_conn(ip, port, self.pid) for ip, port in self.listens])

    def memory_info(self) -> SimpleNamespace:
        return self._read("memory_info", SimpleNamespace(rss=self.rss))

    def cpu_times(self) -> SimpleNamespace:
        return self._read("cpu_times", SimpleNamespace(user=self.cpu, system=0.0))

    def cpu_percent(self, interval: Optional[float] = None) -> float:
        return self._read("cpu_percent", self.cpu)

    def is_running(self) -> bool:
        return True

    def children(self, recursive: bool = False) -> List["Proc"]:
        assert self.machine is not None
        direct = [p for p in self.machine.procs if p.ppid_ == self.pid]
        if not recursive:
            return direct
        return direct + [g for child in direct for g in child.children(recursive=True)]


def _conn(ip: str, port: int, pid: Optional[int]) -> SimpleNamespace:
    return SimpleNamespace(status=psutil.CONN_LISTEN, laddr=SimpleNamespace(ip=ip, port=port), pid=pid)


class Machine:
    """A process table of one platform, offering the part of ``psutil`` the probes call.

    Patch it over a probe module's own ``psutil`` name, never over the real module.
    """

    CONN_LISTEN = psutil.CONN_LISTEN
    Error = psutil.Error
    AccessDenied = psutil.AccessDenied
    NoSuchProcess = psutil.NoSuchProcess
    ZombieProcess = psutil.ZombieProcess
    TimeoutExpired = psutil.TimeoutExpired

    def __init__(self, platform: Platform, *procs: Proc) -> None:
        self.platform = platform
        self.procs = list(procs)
        for proc in self.procs:
            proc.machine = self

    def net_connections(self, kind: str = "inet") -> list:
        if not self.platform.scan_allowed:
            raise psutil.AccessDenied()
        return [
            _conn(ip, port, None if p.owner_hidden else p.pid)
            for p in self.procs
            for ip, port in p.listens
        ]

    def run(self, argv: Sequence[str], timeout: float) -> SimpleNamespace:
        """The listener scan's commands. The socket table names every listener; ``lsof``
        skips the sockets of a process whose owner is hidden."""
        rows = [(f"[{ip}]" if ":" in ip else ip, port, p) for p in self.procs for ip, port in p.listens]
        if argv[0] == "lsof":
            out = [f"p{p.pid}\nf3\nn{host}:{port}" for host, port, p in rows if not p.owner_hidden]
        elif argv[0] == "ss":
            out = ["State Recv-Q Send-Q Local Address:Port Peer Address:Port"]
            out += [f"LISTEN 0 128 {host}:{port} 0.0.0.0:*" for host, port, _ in rows]
        elif self.platform.sys_platform == "darwin":
            out = ["Proto Recv-Q Send-Q  Local Address  Foreign Address  (state)"]
            out += [f"tcp4 0 0 {host.strip('[]')}.{port} *.* LISTEN" for host, port, _ in rows]
        else:
            out = ["  Proto  Local Address  Foreign Address  State  PID"]
            out += [f"  TCP  {host}:{port}  0.0.0.0:0  LISTENING  {p.pid}" for host, port, p in rows]
        stdout = "".join(f"{line}\n" for line in out)  # an empty lsof answer prints nothing
        return SimpleNamespace(returncode=0, stdout=stdout, stderr="")

    def scan_listeners(self, port: Optional[int] = None) -> ScanResult:
        return scan_listeners(port, runner=self.run, platform=self.platform.sys_platform)

    def process_iter(self, attrs: Optional[Sequence[str]] = None) -> List[Proc]:
        """Like psutil, an attribute that is refused arrives in ``info`` as ``None``."""
        for proc in self.procs:
            proc.info = {}
            for attr in attrs or ():
                if attr == "pid":
                    proc.info[attr] = proc.pid
                    continue
                try:
                    proc.info[attr] = getattr(proc, attr)()
                except psutil.Error:
                    proc.info[attr] = None
        return list(self.procs)

    def Process(self, pid: int) -> Proc:  # noqa: N802 - psutil's own spelling
        for proc in self.procs:
            if proc.pid == pid:
                return proc
        raise psutil.NoSuchProcess(pid)

    def pid_exists(self, pid: int) -> bool:
        return any(p.pid == pid for p in self.procs)

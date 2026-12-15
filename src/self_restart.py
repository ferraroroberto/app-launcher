"""Restart this app from its own page: the server half of the page-foot restart.

Tapping the build readout in the page foot opens a sheet that posts here
(``app/webapp/static/_vendored/page-foot/restart-sheet.js``). This module runs
one of the app's declared restart recipes and records how it ended, so the
page can tell a finished restart from a failed or vanished one.

**Only declared recipes run.** The app passes its targets in code, each one a
fixed argv (normally :data:`TRAY_RESTART`, the repo's own ``tray.bat
--restart``). The client sends a target id and nothing else: never a command,
a path or a pid. This module kills nothing itself; the recipe owns that.

**The runner survives the app's exit.** ``tray.bat --restart`` kills the
tray's whole process tree with ``taskkill /T``, and this webapp is in that
tree. A plain child would die mid-restart, and ``DETACHED_PROCESS`` or
``CREATE_NEW_PROCESS_GROUP`` do not take it out of the tree; only
re-parenting does. So the runner starts through ``cmd /c start``: the
intermediate ``cmd`` exits, the runner has no live parent, and ``/T`` cannot
reach it. The runner inherits no handle but its standard ones, so it never
holds the app's listening socket (a port reclaim would otherwise kill it).

**The recipe runs from the path the app was launched from.** A fleet root
reached through a junction has two spellings, and the tray recipe finds its
processes by command line. :func:`launch_root` takes the checkout from this
process's own ``sys.prefix``, which keeps the spelling the tray used;
``Path.resolve()`` would swap it for the junction target.

**Every ending is recorded as its own state:** ``ok``, ``failed`` (non-zero
exit), ``timeout``, ``error`` (the recipe could not start), and ``unknown``
for a run still marked ``running`` past its timeout (the runner vanished).
None of them is folded into success. The record is ``<status_dir>/last.json``
and the recipe's output ``<status_dir>/last.log``. A finished run's record also
carries ``head``, the checkout's short SHA as the recipe ended (``null`` when
git could not say), which the page compares with the served build.

**Auth belongs to the app.** :func:`restart_router` requires a ``guard``
dependency, the same one the app's other write routes use, and has no
default, so the routes cannot be mounted open. The POST also requires an
``Origin`` that matches the request's own host, so another site cannot post
a restart from a signed-in browser.

**Checking for an update runs once per process start, and on a tap.**
``POST /api/restart/check`` fetches the remote default branch and says where
the checkout stands (up to date, behind, ahead, diverged, dirty, on another
branch, or unknown with the reason); ``POST /api/restart/pull`` fast-forwards a
clean checkout that is only behind; a live file the range stops tracking is
copied aside, the merge runs, and the copy is put back and named in the
answer. The same check also runs once on a background
thread when the app starts (a startup handler on the router, so never at
import and never blocking boot), and ``GET /api/restart/startup-check`` serves
its cached result. A mounted sub-app or a disabled lifespan never runs that
handler; an app built that way passes ``start_on_read=True`` so the first read
of that route starts the check instead. Off by default, because a disabled
lifespan is also how a test or worktree copy switches the check off. When the
app's "Update automatically" setting
(``GET``/``POST /api/restart/auto-update``, off by default) is on and that
check finds the checkout ``behind``, it runs the same guarded pull and records
``pulled``, ``refused`` or ``failed``. It never restarts: the page offers the
restart and the owner taps it. Nothing fetches on a timer, and the only
``GET`` that can fetch is that first startup-check read, with ``start_on_read``.
Every git call runs with ``GIT_OPTIONAL_LOCKS=0``, no prompt, no console and
a timeout; a held index lock is reported, never removed.

Wiring (in the app, not here):

    from src.runtime_data import runtime_data_dir
    from src.self_restart import TRAY_RESTART, RestartTarget, restart_router

    app.include_router(restart_router(
        targets=[RestartTarget("app", "Restart app", TRAY_RESTART)],
        status_dir=runtime_data_dir("my-app", create=True) / "restart",
        guard=require_auth,   # the dependency the app's write routes use
    ))

Vendor-verbatim: adopters copy this file byte-identical into their own
``src/`` (manifest key ``self_restart``). It imports nothing from the app or
from ``src.runtime_data``: the status folder is a call-site argument. The
runner is ``python -m src.self_restart run <spec>``. Stdlib-only at import;
FastAPI is imported only inside :func:`restart_router`.
"""

# No ``from __future__ import annotations`` here, deliberately: FastAPI reads
# the handlers' annotations at runtime, and ``Request`` is imported inside
# ``restart_router``, so a stringified annotation would not resolve.
# Python 3.9 stays supported: ``Optional[X]`` not ``X | None``.

import json
import logging
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, Optional, Union
from urllib.parse import urlsplit

if TYPE_CHECKING:
    from fastapi import APIRouter

logger = logging.getLogger(__name__)

#: ``CREATE_NO_WINDOW`` on Windows, a no-op elsewhere. Derived locally so a
#: byte-identical copy resolves without ``src.no_window``.
_NO_WINDOW: int = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0

#: The fleet tray's one canonical restart, run from the checkout root.
#: Spelled through ``cmd.exe /c`` because CreateProcess does not run a batch
#: file reliably on its own. The batch file is path-qualified because ``cmd``
#: skips the working directory when ``NoDefaultCurrentDirectoryInExePath`` is
#: set (this fleet's Windows host sets it), so a bare ``tray.bat`` is not found.
TRAY_RESTART: tuple[str, ...] = ("cmd.exe", "/c", ".\\tray.bat", "--restart")

#: A tray restart reclaims ports, starts the tray and waits for the new build
#: to answer; three minutes covers a cold start on a busy box.
DEFAULT_TIMEOUT_S = 180
#: How long past its timeout a ``running`` record is still believed before it
#: reads ``unknown``: the runner records the timeout itself, so a record still
#: running after this margin means the runner is gone.
_STALE_GRACE_S = 30
#: Lets the 202 answer leave before the recipe starts tearing the app down.
_START_DELAY_S = 1.0
#: Enough of the recipe's output to say why it failed, no more.
_LOG_TAIL_LINES = 20

#: A run's state: ``running`` until the runner records one of the final
#: states; ``unknown`` is never written, only derived (see
#: :func:`derive_restart_state`). Declared in ``.fleet.toml``
#: ``[[state_machines]]`` as this module's one state machine.
RestartState = Literal["running", "ok", "failed", "timeout", "error", "unknown"]
FINAL_STATES: tuple[RestartState, ...] = ("ok", "failed", "timeout", "error")
_ID_PATTERN = re.compile(r"^[a-z][a-z0-9-]{0,31}$")


@dataclass(frozen=True)
class RestartTarget:
    """One declared restart: what the sheet offers and the argv it runs."""

    id: str
    label: str
    command: tuple[str, ...]
    #: Non-empty means the sheet asks a second time and shows this text. A
    #: callable is run on every ``GET``, and the sheet reads it each time it
    #: opens, so a warning that depends on live state is never stale.
    warning: Union[str, Callable[[], str]] = ""
    timeout_s: int = DEFAULT_TIMEOUT_S


def warning_text(target: RestartTarget) -> str:
    """The target's warning as of now; a callable that fails reads as a generic warning.

    A broken check must not silently drop the second confirmation, so it
    degrades to a non-empty text rather than to "no warning".
    """
    warning = target.warning
    if not callable(warning):
        return warning
    try:
        return str(warning())
    except Exception:
        logger.exception("⚠️ restart target %s: its warning could not be computed", target.id)
        return "Could not check what this restart interrupts."


def launch_root() -> Path:
    """The checkout as this process's launch spelled it (see module docstring)."""
    if sys.prefix != sys.base_prefix:
        return Path(os.path.abspath(sys.prefix)).parent
    return Path(os.path.abspath(__file__)).parent.parent


def derive_restart_state(record: dict[str, Any], now: float) -> RestartState:
    """The record's state as of ``now``: a ``running`` one past its timeout is ``unknown``."""
    state = record.get("state")
    if state in FINAL_STATES:
        return state  # type: ignore[no-any-return]
    if state != "running":
        return "unknown"
    deadline = float(record.get("started_ts", 0)) + float(record.get("timeout_s", 0)) + _STALE_GRACE_S
    return "unknown" if now > deadline else "running"


def _now_iso() -> str:
    return datetime.now().replace(microsecond=0).isoformat()


class RestartStore:
    """The one restart record (``last.json``) and its output (``last.log``)."""

    def __init__(self, status_dir: Path) -> None:
        self.status_dir = Path(status_dir)
        self.record_path = self.status_dir / "last.json"
        self.spec_path = self.status_dir / "spec.json"
        self.log_path = self.status_dir / "last.log"

    def _write_json(self, path: Path, data: dict[str, Any]) -> None:
        # runtime-write-exempt: status_dir comes from the app's runtime_data_dir
        self.status_dir.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        # runtime-write-exempt: under status_dir, from the app's runtime_data_dir
        tmp.write_text(json.dumps(data), encoding="utf-8")
        os.replace(tmp, path)

    def read(self) -> Optional[dict[str, Any]]:
        try:
            data = json.loads(self.record_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        return data if isinstance(data, dict) else None

    def write(self, record: dict[str, Any]) -> None:
        self._write_json(self.record_path, record)

    def write_spec(self, spec: dict[str, Any]) -> None:
        self._write_json(self.spec_path, spec)

    def current(self, now: Optional[float] = None) -> Optional[dict[str, Any]]:
        """The record, with a ``running`` one past its timeout read as ``unknown``."""
        record = self.read()
        if record is None:
            return None
        return dict(record, state=derive_restart_state(record, time.time() if now is None else now))

    def finish(
        self, restart_id: str, state: str, exit_code: Optional[int], extra: Optional[dict[str, Any]] = None,
    ) -> None:
        record = self.read() or {}
        if record.get("id") != restart_id:
            logger.warning("⚠️ restart record moved on before %s finished; leaving it", restart_id)
            return
        record.update(extra or {}, state=state, exit_code=exit_code, finished_at=_now_iso())
        self.write(record)

    def log_tail(self, lines: int = _LOG_TAIL_LINES) -> list[str]:
        try:
            text = self.log_path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return []
        return [line for line in text.splitlines() if line.strip()][-lines:]


def spawn_detached(spec_path: Path, root: Path, python: Optional[str] = None) -> None:
    """Start the runner outside this process's tree (see module docstring)."""
    argv = [python or sys.executable, "-m", "src.self_restart", "run", str(spec_path)]
    devnull = subprocess.DEVNULL
    if sys.platform == "win32":
        # A string, not a list: ``start`` takes its window title as a bare
        # ``""``, which list2cmdline would escape into ``\"\"``.
        cmdline = 'cmd.exe /c start "" /b ' + subprocess.list2cmdline(argv)
        subprocess.Popen(
            cmdline, cwd=str(root), stdin=devnull, stdout=devnull, stderr=devnull,
            close_fds=True, creationflags=_NO_WINDOW,
        )
    else:
        subprocess.Popen(
            argv, cwd=str(root), stdin=devnull, stdout=devnull, stderr=devnull,
            close_fds=True, start_new_session=True, creationflags=_NO_WINDOW,
        )


def run_spec(spec_path: Path) -> str:
    """The runner: run the recipe in the spec, record how it ended, return the state."""
    spec = json.loads(Path(spec_path).read_text(encoding="utf-8"))
    store = RestartStore(Path(spec_path).parent)
    restart_id = str(spec["id"])
    time.sleep(float(spec.get("delay_s", _START_DELAY_S)))
    exit_code: Optional[int] = None
    # runtime-write-exempt: under status_dir, from the app's runtime_data_dir
    with open(store.log_path, "w", encoding="utf-8") as out:
        try:
            done = subprocess.run(
                list(spec["command"]), cwd=spec["root"], stdin=subprocess.DEVNULL,
                stdout=out, stderr=subprocess.STDOUT, timeout=float(spec["timeout_s"]),
                creationflags=_NO_WINDOW, check=False,
            )
            exit_code = done.returncode
            state = "ok" if exit_code == 0 else "failed"
        except subprocess.TimeoutExpired:
            state = "timeout"
            out.write(f"restart recipe did not finish within {spec['timeout_s']}s\n")
        except OSError as exc:
            state = "error"
            out.write(f"restart recipe could not start: {exc}\n")
    # The commit the restarted app should be serving, read now rather than
    # remembered from a pull: the checkout can move by any other route.
    head = _git(Path(spec["root"]), "rev-parse", "--short", "HEAD")
    if not head.ok:
        logger.warning("⚠️ restart %s: could not read the checkout's commit: %s", restart_id, head.reason)
    store.finish(restart_id, state, exit_code, {"head": head.out if head.ok else None})
    logger.info("ℹ️ restart %s (%s) ended: %s exit=%s", restart_id, spec.get("target"), state, exit_code)
    return state


#: Where a check stands. ``unknown`` means a git step failed or timed out: it
#: is never read as ``up-to-date``. Only ``behind`` offers a pull.
UpdateState = Literal["up-to-date", "behind", "ahead", "diverged", "dirty", "wrong-branch", "unknown"]
#: A fetch crosses the network; every other git step is local.
_FETCH_TIMEOUT_S = 30
_GIT_TIMEOUT_S = 10
_MERGE_TIMEOUT_S = 60
#: Enough subjects to say what a pull brings without flooding a phone screen.
_MAX_SUBJECTS = 20


@dataclass(frozen=True)
class _GitResult:
    ok: bool
    out: str
    reason: str
    #: The exit code; ``None`` when git did not run to an exit.
    code: Optional[int] = None


def _git(root: Path, *args: str, timeout: float = _GIT_TIMEOUT_S) -> _GitResult:
    """One git call: no optional locks, no prompt, no console, bounded.

    ``GIT_OPTIONAL_LOCKS=0`` keeps a read from leaving an index lock behind;
    ``GIT_TERMINAL_PROMPT=0`` makes a fetch that needs credentials fail rather
    than wait for a prompt nobody can answer.
    """
    env = dict(os.environ, GIT_OPTIONAL_LOCKS="0", GIT_TERMINAL_PROMPT="0", GCM_INTERACTIVE="never")
    try:
        done = subprocess.run(
            ["git", "-C", str(root), *args], stdin=subprocess.DEVNULL, capture_output=True,
            text=True, encoding="utf-8", errors="replace", timeout=timeout, env=env,
            creationflags=_NO_WINDOW, check=False,
        )
    except subprocess.TimeoutExpired:
        return _GitResult(False, "", f"git {args[0]} did not finish within {timeout:g}s")
    except OSError as exc:
        return _GitResult(False, "", f"git could not start: {exc}")
    if done.returncode != 0:
        lines = [line.strip() for line in (done.stderr or done.stdout).splitlines() if line.strip()]
        detail = lines[-1] if lines else f"exit {done.returncode}"
        return _GitResult(False, done.stdout, f"git {args[0]} failed: {detail}", done.returncode)
    return _GitResult(True, done.stdout.strip(), "", 0)


def default_branch(root: Path) -> str:
    """The remote's default branch from ``origin/HEAD``, else ``main``."""
    head = _git(root, "symbolic-ref", "--short", "refs/remotes/origin/HEAD")
    if head.ok and head.out.startswith("origin/"):
        return head.out[len("origin/"):]
    return "main"


def _counts(root: Path, remote: str) -> Union[tuple[int, int], _GitResult]:
    """``(behind, ahead)`` of HEAD against ``remote``, or the failed git result."""
    counts = _git(root, "rev-list", "--left-right", "--count", f"HEAD...{remote}")
    if not counts.ok:
        return counts
    try:
        ahead, behind = (int(part) for part in counts.out.split())
    except ValueError:
        return _GitResult(False, counts.out, f"unexpected rev-list answer: {counts.out!r}")
    return behind, ahead


def inspect_update(root: Path, *, fetch: bool) -> dict[str, Any]:
    """Where the checkout stands against its remote default branch.

    ``fetch`` refreshes the remote branch first; the pull re-inspects without
    it, so it acts on exactly what the user was shown. Every failed git step
    answers ``unknown`` with its reason.
    """
    branch_name = default_branch(root)
    remote = f"origin/{branch_name}"
    base: dict[str, Any] = {"branch": branch_name, "behind": 0, "ahead": 0, "subjects": []}

    def unknown(result: _GitResult) -> dict[str, Any]:
        return dict(base, state="unknown", reason=result.reason)

    if fetch:
        fetched = _git(root, "fetch", "--quiet", "origin", branch_name, timeout=_FETCH_TIMEOUT_S)
        if not fetched.ok:
            return unknown(fetched)
    current = _git(root, "rev-parse", "--abbrev-ref", "HEAD")
    if not current.ok:
        return unknown(current)
    counts = _counts(root, remote)
    if isinstance(counts, _GitResult):
        return unknown(counts)
    status = _git(root, "status", "--porcelain", "--untracked-files=no")
    if not status.ok:
        return unknown(status)
    behind, ahead = counts
    base.update(behind=behind, ahead=ahead, current=current.out)
    if behind:
        log = _git(root, "log", "--format=%s", f"-n{_MAX_SUBJECTS}", f"HEAD..{remote}")
        if not log.ok:
            return unknown(log)
        base["subjects"] = log.out.splitlines()
    # Untracked files do not count: a live config is untracked on purpose,
    # and git itself refuses a merge that would overwrite one.
    if current.out != branch_name:
        state: UpdateState = "wrong-branch"
    elif status.out:
        state = "dirty"
    elif behind and ahead:
        state = "diverged"
    elif ahead:
        state = "ahead"
    elif behind:
        state = "behind"
    else:
        state = "up-to-date"
    return dict(base, state=state)


def _untracked_live_paths(root: Path, remote: str) -> Union[list[str], _GitResult]:
    """Paths the range removes that exist on disk and the target's ignore rules ignore.

    A merge that untracks a machine-local file deletes the live copy even
    though the file is ignored afterwards, so the pull keeps a copy of each of
    these and puts it back. The target's root ``.gitignore`` is checked on top
    of the current rules.
    """
    # quotePath off: a non-ASCII name prints as itself, not as a quoted octal escape.
    removed = _git(root, "-c", "core.quotePath=false", "diff", "--name-status", "-M", "--diff-filter=DR",
                   f"HEAD..{remote}")
    if not removed.ok:
        return removed
    paths = [line.split("\t")[1] for line in removed.out.splitlines() if "\t" in line]
    on_disk = [path for path in paths if (root / path).is_file()]
    if not on_disk:
        return []
    target_ignore = _git(root, "show", f"{remote}:.gitignore")
    with tempfile.TemporaryDirectory() as scratch:
        rules = Path(scratch) / "target.gitignore"
        # runtime-write-exempt: a throwaway file in the system temp folder
        rules.write_text(target_ignore.out if target_ignore.ok else "", encoding="utf-8")
        live: list[str] = []
        for path in on_disk:
            check = _git(
                root, "-c", f"core.excludesFile={rules.as_posix()}", "check-ignore", "-q", "--no-index", "--", path,
            )
            # check-ignore answers 0 for ignored, 1 for not ignored; anything else is unknown.
            if check.ok:
                live.append(path)
            elif check.code != 1:
                return check
    return live


def _copy_file(source: Path, dest: Path) -> None:
    """Copy one live file, bytes and timestamps: aside before the merge, back after it."""
    # runtime-write-exempt: the temp stash, or the live file's own place in the checkout
    dest.parent.mkdir(parents=True, exist_ok=True)
    # runtime-write-exempt: the temp stash, or the live file's own place in the checkout
    shutil.copy2(source, dest)


def _restore_kept(root: Path, stash: Path, paths: list[str]) -> tuple[list[str], list[str]]:
    """``(restored, kept_aside)``: each kept path the merge removed, put back or not."""
    restored: list[str] = []
    kept_aside: list[str] = []
    for path in paths:
        target = root / path
        if target.exists():
            continue  # the merge kept or re-added it: nothing was lost
        try:
            _copy_file(stash / path, target)
        except OSError as exc:
            logger.warning("⚠️ update could not put back %s: %s", path, exc)
            kept_aside.append(path)
        else:
            restored.append(path)
    return restored, kept_aside


def pull_update(root: Path, restart_running: bool = False) -> dict[str, Any]:
    """Fast-forward to the fetched remote default branch, or say why not.

    Answers ``pulled`` (with the new short SHA, and ``restored``: the live
    files the range stops tracking, kept and put back), ``refused`` (nothing
    was changed), ``failed`` (git refused the merge itself, reported as is) or
    ``kept-aside`` (the merge landed but a live file it untracked could not be
    put back; its copy stays in ``stash``).
    """
    def refused(reason: str, **extra: Any) -> dict[str, Any]:
        return dict(extra, state="refused", reason=reason)

    if restart_running:
        return refused("a restart is running")
    check = inspect_update(root, fetch=False)
    if check["state"] != "behind":
        return refused(f"the checkout is {check['state']}", check=check)
    lock = _git(root, "rev-parse", "--git-path", "index.lock")
    if not lock.ok:
        return refused(lock.reason, check=check)
    if (root / lock.out).exists():
        return refused("git's index is locked by another process; nothing was changed", check=check)
    remote = f"origin/{check['branch']}"
    live = _untracked_live_paths(root, remote)
    if isinstance(live, _GitResult):
        return refused(f"could not tell whether the pull removes a live file: {live.reason}", check=check)
    stash: Optional[Path] = None
    if live:
        stash = Path(tempfile.mkdtemp(prefix="self-restart-keep-"))
        for path in live:
            try:
                _copy_file(root / path, stash / path)
            except OSError as exc:
                shutil.rmtree(stash, ignore_errors=True)
                return refused(f"could not keep a copy of {path}, which the pull stops tracking: {exc}; "
                               "nothing was changed", check=check)
    merged = _git(root, "merge", "--ff-only", "--quiet", remote, timeout=_MERGE_TIMEOUT_S)
    # Runs after a failed merge too: a file missing for any reason goes back.
    restored, kept_aside = _restore_kept(root, stash, live) if stash else ([], [])
    if stash and not kept_aside:
        shutil.rmtree(stash, ignore_errors=True)
    sha = _git(root, "rev-parse", "--short", "HEAD")
    if kept_aside:
        reason = f"could not put back {', '.join(kept_aside)}; a copy is kept in {stash}"
        logger.warning("⚠️ update pull: %s", reason)
        return {"state": "kept-aside", "reason": reason, "sha": sha.out if sha.ok else None,
                "restored": restored, "kept_aside": kept_aside, "stash": str(stash)}
    if not merged.ok:
        logger.warning("⚠️ update pull failed: %s", merged.reason)
        return {"state": "failed", "reason": merged.reason}
    logger.info("ℹ️ update pulled %s commit(s) onto %s", check["behind"], check["branch"])
    for path in restored:
        logger.info("ℹ️ update kept %s, which the pull stops tracking", path)
    return {"state": "pulled", "sha": sha.out if sha.ok else None, "pulled": check["behind"], "restored": restored}


class AutoUpdateSetting:
    """The app's "Update automatically" switch, off unless it was turned on.

    Kept as ``{"auto_update": bool}`` in a JSON file the app names (by default
    ``settings.json`` under the restart ``status_dir``, the app's own runtime
    data). An app with a settings store of its own passes any object with the
    same ``get``/``set`` pair to :func:`restart_router` instead.
    """

    def __init__(self, path: Path) -> None:
        self.path = Path(path)

    def get(self) -> bool:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return False
        except (OSError, ValueError) as exc:
            logger.warning("⚠️ auto-update setting unreadable, treated as off: %s", exc)
            return False
        return isinstance(data, dict) and data.get("auto_update") is True

    def set(self, on: bool) -> None:
        # runtime-write-exempt: the path comes from the app's runtime_data_dir
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(self.path.name + ".tmp")
        # runtime-write-exempt: beside the setting, under the app's runtime_data_dir
        tmp.write_text(json.dumps({"auto_update": bool(on)}), encoding="utf-8")
        os.replace(tmp, self.path)


#: How long the startup check waits for a tapped check or pull to finish
#: before it reads ``unknown``: a fetch is 30 s and a merge 60 s at most.
_STARTUP_LOCK_WAIT_S = _FETCH_TIMEOUT_S + _MERGE_TIMEOUT_S


class StartupCheck:
    """The one update check per process start, and its cached answer.

    :meth:`start` is idempotent: the router registers it as a startup handler
    (the app may hold more than one copy) and, with ``start_on_read``, the
    startup-check route calls it too, for a host that never runs the handler. Until the thread records an
    answer, :meth:`snapshot` reads ``checking``; before any :meth:`start` it
    reads ``not-started``. Both are their own state, never ``up-to-date``.
    """

    def __init__(
        self, checkout: Path, store: RestartStore, busy: threading.Lock, setting: Any, target: str,
    ) -> None:
        self.checkout = checkout
        self.store = store
        self.busy = busy
        self.setting = setting
        self.target = target
        self._started = False
        self._result: Optional[dict[str, Any]] = None
        self._guard = threading.Lock()

    def start(self) -> bool:
        """Start the check unless it already started; true when this call did."""
        with self._guard:
            if self._started:
                return False
            self._started = True
        threading.Thread(target=self._run, name="startup-update-check", daemon=True).start()
        return True

    def snapshot(self) -> dict[str, Any]:
        with self._guard:
            if self._result is not None:
                return dict(self._result, target=self.target)
            return {"state": "checking" if self._started else "not-started", "target": self.target}

    def _run(self) -> None:
        try:
            result = self.check()
        except Exception as exc:
            logger.exception("❌ startup update check crashed")
            result = {"state": "unknown", "reason": f"the startup check crashed: {exc}", "checked_at": _now_iso()}
        with self._guard:
            self._result = result

    def check(self) -> dict[str, Any]:
        """Check once and, with the setting on and the checkout ``behind``, pull."""
        auto = bool(self.setting.get())
        if not self.busy.acquire(timeout=_STARTUP_LOCK_WAIT_S):
            return {"state": "unknown", "reason": "another update check or pull did not finish",
                    "auto_update": auto, "checked_at": _now_iso()}
        try:
            result = dict(inspect_update(self.checkout, fetch=True), auto_update=auto, checked_at=_now_iso())
            if auto and result["state"] == "behind":
                running = self.store.current()
                result["pull"] = pull_update(
                    self.checkout, restart_running=running is not None and running.get("state") == "running",
                )
        finally:
            self.busy.release()
        pull = result.get("pull") or {}
        logger.info(
            "ℹ️ startup update check: %s (behind %s, ahead %s, auto-update %s, pull %s)",
            result["state"], result.get("behind"), result.get("ahead"), auto, pull.get("state", "none"),
        )
        return result


def _same_origin(origin: Optional[str], host: Optional[str]) -> bool:
    if not origin or not host:
        return False
    return urlsplit(origin).netloc.lower() == host.lower()


def _check_targets(targets: Sequence[RestartTarget]) -> dict[str, RestartTarget]:
    by_id: dict[str, RestartTarget] = {}
    for target in targets:
        if not _ID_PATTERN.match(target.id):
            raise ValueError(f"restart target id {target.id!r} must match {_ID_PATTERN.pattern}")
        if target.id in by_id:
            raise ValueError(f"restart target id {target.id!r} is declared twice")
        if not target.command:
            raise ValueError(f"restart target {target.id!r} has no command")
        by_id[target.id] = target
    return by_id


def _public_record(store: RestartStore) -> Optional[dict[str, Any]]:
    """The current run record as ``GET /api/restart`` shows it, with the log tail of a failed run."""
    record = store.current()
    if record is None:
        return None
    keys = ("id", "target", "state", "exit_code", "started_at", "finished_at")
    shown = {key: record.get(key) for key in keys}
    # Absent (no runner finished) differs from null (it could not be read).
    if "head" in record:
        shown["head"] = record["head"]
    if shown["state"] in ("failed", "timeout", "error", "unknown"):
        shown["log_tail"] = store.log_tail()
    return shown


def restart_router(
    *,
    targets: Sequence[RestartTarget],
    status_dir: Path,
    guard: Callable[..., Any],
    root: Optional[Path] = None,
    spawn: Callable[[Path, Path], None] = spawn_detached,
    update: bool = True,
    auto_update: Optional[Any] = None,
    startup_target: Optional[str] = None,
    start_on_read: bool = False,
) -> Any:
    """``GET``/``POST /api/restart`` behind ``guard``; see the module docstring.

    With ``update`` (the default) it also serves ``POST /api/restart/check``
    and ``POST /api/restart/pull``, the sheet's on-demand update, and runs the
    startup check (``GET /api/restart/startup-check``) with its setting
    (``GET``/``POST /api/restart/auto-update``). ``auto_update`` is the
    setting's store, any object with ``get() -> bool`` and ``set(bool)``
    (default: :class:`AutoUpdateSetting` in ``status_dir``). ``startup_target``
    is the declared target the startup toast restarts (default: the first).
    ``start_on_read`` lets the first startup-check read start the check, for
    an app whose host never runs router startup handlers (a mounted sub-app,
    lifespan off); off, a copy that skips startup never fetches or pulls.
    """
    from fastapi import APIRouter, Depends, Request
    from fastapi.responses import JSONResponse

    by_id = _check_targets(targets)
    if startup_target is not None and startup_target not in by_id:
        raise ValueError(f"startup target {startup_target!r} is not a declared restart target")
    store = RestartStore(status_dir)
    checkout = root if root is not None else launch_root()
    router = APIRouter(dependencies=[Depends(guard)])

    @router.get("/api/restart")
    def restart_status() -> dict[str, Any]:
        return {
            "targets": [{"id": t.id, "label": t.label, "warning": warning_text(t)} for t in targets],
            "last": _public_record(store),
            "update": update,
        }

    @router.post("/api/restart")
    async def restart_start(request: Request) -> JSONResponse:
        if not _same_origin(request.headers.get("origin"), request.headers.get("host")):
            return JSONResponse({"error": "origin does not match this app"}, status_code=403)
        try:
            body = await request.json()
        except ValueError:
            body = None
        requested = body.get("target") if isinstance(body, dict) else None
        target = by_id.get(requested) if isinstance(requested, str) else None
        if target is None:
            return JSONResponse({"error": "unknown restart target"}, status_code=400)
        running = store.current()
        if running is not None and running.get("state") == "running":
            return JSONResponse(
                {"error": "a restart is already running", "restart_id": running.get("id")},
                status_code=409,
            )
        restart_id = uuid.uuid4().hex[:12]
        record = {
            "id": restart_id, "target": target.id, "state": "running",
            "started_at": _now_iso(), "started_ts": time.time(), "timeout_s": target.timeout_s,
        }
        store.write(record)
        store.write_spec({
            "id": restart_id, "target": target.id, "command": list(target.command),
            "root": str(checkout), "timeout_s": target.timeout_s,
        })
        try:
            spawn(store.spec_path, checkout)
        except OSError as exc:
            logger.error("❌ restart %s could not start its runner: %s", restart_id, exc)
            store.finish(restart_id, "error", None)
            return JSONResponse({"error": "could not start the restart", "restart_id": restart_id}, status_code=500)
        logger.info("ℹ️ restart %s (%s) started from %s", restart_id, target.id, checkout)
        return JSONResponse(
            {"restart_id": restart_id, "target": target.id, "started_at": record["started_at"]},
            status_code=202,
        )

    if update:
        _mount_update_and_startup(
            router, checkout, store, targets, status_dir, auto_update, startup_target, start_on_read,
        )
    return router


def _mount_update_and_startup(
    router: "APIRouter",
    checkout: Path,
    store: RestartStore,
    targets: Sequence[RestartTarget],
    status_dir: Path,
    auto_update: Optional[Any],
    startup_target: Optional[str],
    start_on_read: bool,
) -> None:
    """The sheet's on-demand update routes, plus the startup check when a target exists."""
    busy = threading.Lock()
    _mount_update_routes(router, checkout, store, busy)
    # The startup toast restarts a declared target, so with none there is nothing to offer.
    if targets:
        setting = auto_update if auto_update is not None else AutoUpdateSetting(Path(status_dir) / "settings.json")
        startup = StartupCheck(checkout, store, busy, setting, startup_target or targets[0].id)
        _mount_startup_routes(router, startup, start_on_read=start_on_read)


def _mount_startup_routes(router: "APIRouter", startup: StartupCheck, *, start_on_read: bool) -> None:
    """The startup check (from a startup handler, or its first read when opted in), its answer and the setting."""
    from fastapi import Request
    from fastapi.responses import JSONResponse

    setting = startup.setting
    router.add_event_handler("startup", startup.start)

    @router.get("/api/restart/startup-check")
    def startup_check() -> dict[str, Any]:
        if start_on_read and startup.start():
            logger.info("ℹ️ startup update check started by its first read: the router's startup handler never ran")
        return startup.snapshot()

    @router.get("/api/restart/auto-update")
    def auto_update_get() -> dict[str, Any]:
        return {"enabled": bool(setting.get())}

    @router.post("/api/restart/auto-update")
    async def auto_update_set(request: Request) -> Any:
        if not _same_origin(request.headers.get("origin"), request.headers.get("host")):
            return JSONResponse({"error": "origin does not match this app"}, status_code=403)
        try:
            body = await request.json()
        except ValueError:
            body = None
        enabled = body.get("enabled") if isinstance(body, dict) else None
        if not isinstance(enabled, bool):
            return JSONResponse({"error": "enabled must be true or false"}, status_code=400)
        try:
            setting.set(enabled)
        except OSError as exc:
            logger.error("❌ auto-update setting could not be saved: %s", exc)
            return JSONResponse({"error": "the setting could not be saved"}, status_code=500)
        logger.info("ℹ️ auto-update turned %s", "on" if enabled else "off")
        return {"enabled": enabled}


def _mount_update_routes(router: "APIRouter", checkout: Path, store: RestartStore, busy: threading.Lock) -> None:
    """The check and the pull: POST both, so a prefetch can never fetch or merge."""
    from fastapi import Request
    from fastapi.responses import JSONResponse

    def gate(request: Request) -> Optional[JSONResponse]:
        if not _same_origin(request.headers.get("origin"), request.headers.get("host")):
            return JSONResponse({"error": "origin does not match this app"}, status_code=403)
        if not busy.acquire(blocking=False):
            return JSONResponse({"error": "an update check or pull is already running"}, status_code=409)
        return None

    @router.post("/api/restart/check")
    def update_check(request: Request) -> Any:
        refused = gate(request)
        if refused is not None:
            return refused
        try:
            result = inspect_update(checkout, fetch=True)
        finally:
            busy.release()
        logger.info("ℹ️ update check: %s (behind %s, ahead %s)", result["state"], result["behind"], result["ahead"])
        return result

    @router.post("/api/restart/pull")
    def update_pull(request: Request) -> Any:
        refused = gate(request)
        if refused is not None:
            return refused
        try:
            running = store.current()
            result = pull_update(checkout, restart_running=running is not None and running.get("state") == "running")
        finally:
            busy.release()
        return result


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if len(args) != 2 or args[0] != "run":
        sys.stderr.write("usage: python -m src.self_restart run <spec.json>\n")
        return 2
    spec_path = Path(args[1])
    # The runner is console-less and detached: its own breadcrumbs go to a
    # file beside the record, or a crash before ``finish`` would leave only an
    # ``unknown`` state with nothing to explain it.
    # runtime-write-exempt: beside the spec, under the app's runtime_data_dir
    logging.basicConfig(
        filename=str(spec_path.parent / "runner.log"), level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s", encoding="utf-8",
    )
    try:
        state = run_spec(spec_path)
    except Exception:
        logger.exception("❌ restart runner failed before recording an ending")
        return 1
    return 0 if state == "ok" else 1


if __name__ == "__main__":
    sys.exit(main())

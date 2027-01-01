"""The update half of the page-foot restart: check where the checkout stands, then pull.

``inspect_update`` fetches (or not) and says where the checkout stands against
its remote default branch: up to date, behind, ahead, diverged, dirty, on
another branch, or unknown with the reason. ``pull_update`` fast-forwards a
clean checkout that is only behind. A live file the range stops tracking (the
target's ignore rules ignore it) is copied aside, the merge runs, and the copy
is put back and named in the answer, because a merge that untracks a file
deletes the live copy even though it is ignored afterwards. Every answer but
``pulled`` carries ``recovery``, the next step for its cause; where the app
could not finish the pull, that step is the same pull from a terminal:

    python -m src.self_update pull     # in the app's folder, with its own Python

``sync_requirements`` brings the checkout's ``.venv`` in line with its
``requirements.txt`` before a restart: a restart alone would start pulled code
on the old packages. Only the lines that are missing or at the wrong version go
to pip; when the lines cannot be compared, pip gets the whole file. It never
raises: a :class:`SyncResult` that ``failed`` names the package and the reason,
and the caller must not start the new code on it.
``packages_to_install`` answers the same for a requirements text not pulled
yet. A pull from a terminal ends with the same sync. A linked worktree borrows the primary checkout's ``.venv`` through a
junction, so there the sync is skipped: a branch's pins must not reach the live
app. pip may run while the old app still serves: on Windows it renames a
compiled package that is in use, and leaves a ``~name`` folder in
``site-packages`` that nothing imports.

:class:`Steps` holds what an update is doing, step by step, for the sheet to
show while it happens. A step nobody finished is ``unknown``, never ``done``.

Every git call runs with ``GIT_OPTIONAL_LOCKS=0``, no prompt, no console and a
timeout; a held index lock is reported, never removed.

``src/self_restart.py`` mounts these behind ``POST /api/restart/check`` and
``/pull`` and the startup check. This module is the deployed Pull every later
update arrives through, so at import it needs only the standard library: the
untrack pull ratchet (docs/ratchets/safety/untrack-pull-ratchet.md) loads it by path from the
target branch and replays a branch's untrack against it.

Vendor-verbatim: adopters copy this file byte-identical into their own
``src/`` (manifest key ``self_update``). Python 3.9 stays supported:
``Optional[X]`` not ``X | None``.
"""

import importlib
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from importlib import metadata
from pathlib import Path
from typing import Any, Literal, Optional, Union

logger = logging.getLogger(__name__)

#: ``CREATE_NO_WINDOW`` on Windows, a no-op elsewhere. Derived locally so a
#: byte-identical copy resolves without ``src.no_window``.
_NO_WINDOW: int = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0


#: Where a check stands. ``unknown`` means a git step failed or timed out: it
#: is never read as ``up-to-date``. Only ``behind`` offers a pull.
UpdateState = Literal["up-to-date", "behind", "ahead", "diverged", "dirty", "wrong-branch", "unknown"]
#: A fetch crosses the network; every other git step is local.
FETCH_TIMEOUT_S = 30
_GIT_TIMEOUT_S = 10
MERGE_TIMEOUT_S = 60
#: One small wheel over HTTPS; past this the install is a failure, never waited on.
PIN_TIMEOUT_S = 120
#: Enough subjects to say what a pull brings without flooding a phone screen.
_MAX_SUBJECTS = 20


@dataclass(frozen=True)
class GitResult:
    ok: bool
    out: str
    reason: str
    #: The exit code; ``None`` when git did not run to an exit.
    code: Optional[int] = None


def run_git(root: Path, *args: str, timeout: float = _GIT_TIMEOUT_S) -> GitResult:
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
        return GitResult(False, "", f"git {args[0]} did not finish within {timeout:g}s")
    except OSError as exc:
        return GitResult(False, "", f"git could not start: {exc}")
    if done.returncode != 0:
        lines = [line.strip() for line in (done.stderr or done.stdout).splitlines() if line.strip()]
        detail = lines[-1] if lines else f"exit {done.returncode}"
        return GitResult(False, done.stdout, f"git {args[0]} failed: {detail}", done.returncode)
    return GitResult(True, done.stdout.strip(), "", 0)


def default_branch(root: Path) -> str:
    """The remote's default branch from ``origin/HEAD``, else ``main``."""
    head = run_git(root, "symbolic-ref", "--short", "refs/remotes/origin/HEAD")
    if head.ok and head.out.startswith("origin/"):
        return head.out[len("origin/"):]
    return "main"


def _counts(root: Path, remote: str) -> Union[tuple[int, int], GitResult]:
    """``(behind, ahead)`` of HEAD against ``remote``, or the failed git result."""
    counts = run_git(root, "rev-list", "--left-right", "--count", f"HEAD...{remote}")
    if not counts.ok:
        return counts
    try:
        ahead, behind = (int(part) for part in counts.out.split())
    except ValueError:
        return GitResult(False, counts.out, f"unexpected rev-list answer: {counts.out!r}")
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

    def unknown(result: GitResult) -> dict[str, Any]:
        return dict(base, state="unknown", reason=result.reason)

    if fetch:
        fetched = run_git(root, "fetch", "--quiet", "origin", branch_name, timeout=FETCH_TIMEOUT_S)
        if not fetched.ok:
            return unknown(fetched)
    current = run_git(root, "rev-parse", "--abbrev-ref", "HEAD")
    if not current.ok:
        return unknown(current)
    counts = _counts(root, remote)
    if isinstance(counts, GitResult):
        return unknown(counts)
    status = run_git(root, "status", "--porcelain", "--untracked-files=no")
    if not status.ok:
        return unknown(status)
    behind, ahead = counts
    base.update(behind=behind, ahead=ahead, current=current.out)
    if behind:
        log = run_git(root, "log", "--format=%s", f"-n{_MAX_SUBJECTS}", f"HEAD..{remote}")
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


def _untracked_live_paths(root: Path, remote: str) -> Union[list[str], GitResult]:
    """Paths the range removes that exist on disk and the target's ignore rules ignore.

    A merge that untracks a machine-local file deletes the live copy even
    though the file is ignored afterwards, so the pull keeps a copy of each of
    these and puts it back. The target's root ``.gitignore`` is checked on top
    of the current rules.
    """
    # quotePath off: a non-ASCII name prints as itself, not as a quoted octal escape.
    removed = run_git(root, "-c", "core.quotePath=false", "diff", "--name-status", "-M", "--diff-filter=DR",
                   f"HEAD..{remote}")
    if not removed.ok:
        return removed
    paths = [line.split("\t")[1] for line in removed.out.splitlines() if "\t" in line]
    on_disk = [path for path in paths if (root / path).is_file()]
    if not on_disk:
        return []
    target_ignore = run_git(root, "show", f"{remote}:.gitignore")
    with tempfile.TemporaryDirectory() as scratch:
        rules = Path(scratch) / "target.gitignore"
        # runtime-write-exempt: a throwaway file in the system temp folder
        rules.write_text(target_ignore.out if target_ignore.ok else "", encoding="utf-8")
        live: list[str] = []
        for path in on_disk:
            check = run_git(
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


#: The one safe way past a Pull the app could not finish: the same fast-forward
#: from a terminal, which keeps aside every live file the update stops tracking.
TERMINAL_PULL = ("from the app's folder, run `python -m src.self_update pull` with the app's own Python "
                 "(its .venv): it fetches, keeps aside every live file the update stops tracking, "
                 "fast-forwards and puts them back. Never delete a tracked file by hand: that leaves the "
                 "checkout dirty and the Pull refuses again")


def _state_recovery(check: dict[str, Any]) -> Optional[str]:
    """The next step for a checkout the Pull will not touch, by its state; None when there is nothing to do."""
    state, branch = check.get("state"), check.get("branch", "main")
    if state == "dirty":
        return ("a tracked file has local edits: `git status` in the app's folder names it; commit, stash or "
                "`git restore` it, then Pull again")
    if state == "wrong-branch":
        return f"the checkout is on another branch: run `git switch {branch}` in the app's folder, then Pull again"
    if state in ("ahead", "diverged"):
        return ("the checkout has commits the remote lacks: push them, or move them to a branch, from a "
                "terminal, then Pull again")
    if state == "unknown":
        return "check again; if git still fails, " + TERMINAL_PULL
    return None


#: One step of an update. ``unknown``: whoever ran it stopped before saying how it ended.
StepState = Literal["running", "done", "failed", "unknown"]
#: The next step after an install that failed: the sheet and the terminal both show it.
INSTALL_RECOVERY = ("try the restart again; if it fails again, run `python -m pip install -r requirements.txt` in "
                    "the app's folder with its .venv Python, which shows the whole error, then restart")


class Steps:
    """What one update is doing, in order; reporting a step again replaces its earlier line.

    A failed step carries ``package`` (when one is to blame), ``reason`` and ``recovery``.
    """

    def __init__(self) -> None:
        self._steps: list[dict[str, Any]] = []

    def report(self, step_id: str, state: StepState, text: str, **why: str) -> None:
        entry: dict[str, Any] = {"id": step_id, "state": state, "text": text, **why}
        for index, known in enumerate(self._steps):
            if known["id"] == step_id:
                self._steps[index] = entry
                return
        self._steps.append(entry)

    def snapshot(self) -> list[dict[str, Any]]:
        return [dict(entry) for entry in self._steps]

    def clear(self) -> None:
        self._steps = []


def abandoned_steps(steps: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """``steps`` of a run that ended: one still ``running`` was never confirmed, so it reads ``unknown``."""
    return [dict(entry, state="unknown") if entry.get("state") == "running" else entry for entry in steps]


def _commits(count: int) -> str:
    return f"{count} commit{'' if count == 1 else 's'}"


def _helpers_pin(root: Path) -> Optional[str]:
    """The ``fleet-helpers`` line of the checkout's requirements file, or None."""
    try:
        lines = (root / "requirements.txt").read_text(encoding="utf-8").splitlines()
    except OSError:
        return None
    return next((line.strip() for line in lines if line.startswith("fleet-helpers")), None)


def _install_pin(pin: str) -> Optional[str]:
    """Install the one pulled ``fleet-helpers`` line into this interpreter; the reason when it failed.

    Only that line: it is pure Python, so it can be replaced under a running app, which a compiled
    dependency cannot on Windows.
    """
    try:
        done = subprocess.run([sys.executable, "-m", "pip", "install", "-q", "--disable-pip-version-check",
                               "--no-deps", pin], stdin=subprocess.DEVNULL, capture_output=True, text=True,
                              encoding="utf-8", errors="replace", timeout=PIN_TIMEOUT_S, check=False,
                              creationflags=_NO_WINDOW)
    except (OSError, subprocess.SubprocessError) as exc:
        return f"pip did not finish: {type(exc).__name__}"
    if done.returncode == 0:
        return None
    return _pip_reason(done.returncode, done.stderr or done.stdout)


def _install_moved_pin(pin: str, steps: Steps) -> Optional[str]:
    """Install the pulled ``fleet-helpers`` line and report the step; the reason when it failed."""
    try:
        change = change_label(pin)
    except Exception as exc:  # noqa: BLE001 -- an unreadable line still goes to pip, which says what is wrong with it
        logger.warning("⚠️ update: the shared helpers line could not be read: %s", exc)
        change = pin
    steps.report("helpers", "running", f"New shared helpers version found: {change}, installing it")
    problem = _install_pin(pin)
    if problem:
        logger.warning("⚠️ update pulled, but its shared helpers did not install: %s", problem)
        steps.report("helpers", "failed", f"Installing {change} failed", package=change, reason=problem,
                     recovery=INSTALL_RECOVERY)
        return problem
    logger.info("ℹ️ update installed the new shared helpers pin")
    steps.report("helpers", "done", f"Installed {change}")
    return None


def pull_update(root: Path, restart_running: bool = False, steps: Optional[Steps] = None) -> dict[str, Any]:
    """Fast-forward to the fetched remote default branch, or say why not.

    Answers ``pulled`` (with the new short SHA, ``restored``: the live files
    the range stops tracking, kept and put back, and ``installed``: the
    requirement lines installed here, ahead of the restart's own install), ``refused`` (nothing
    was changed), ``failed`` (git refused the merge itself, reported as is, or the
    merge landed but its new ``fleet-helpers`` pin did not install) or
    ``kept-aside`` (the merge landed but a live file it untracked could not be
    put back; its copy stays in ``stash``). Every answer but ``pulled`` names
    its next step in ``recovery``, absent only when there is nothing to do.
    An answer past the refusals also carries ``steps``, which ``steps`` holds live.
    """
    steps = steps if steps is not None else Steps()

    def refused(reason: str, recovery: Optional[str] = TERMINAL_PULL, **extra: Any) -> dict[str, Any]:
        answer = dict(extra, state="refused", reason=reason)
        if recovery:
            answer["recovery"] = recovery
        return answer

    if restart_running:
        return refused("a restart is running", "wait for the restart to finish, then Pull again")
    check = inspect_update(root, fetch=False)
    if check["state"] != "behind":
        return refused(f"the checkout is {check['state']}", _state_recovery(check), check=check)
    lock = run_git(root, "rev-parse", "--git-path", "index.lock")
    if not lock.ok:
        return refused(lock.reason, check=check)
    if (root / lock.out).exists():
        return refused("git's index is locked by another process; nothing was changed",
                       "wait for the other git command to finish, then Pull again; never delete the lock file",
                       check=check)
    remote = f"origin/{check['branch']}"
    live = _untracked_live_paths(root, remote)
    if isinstance(live, GitResult):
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
    pin_before = _helpers_pin(root)
    count = _commits(check["behind"])
    steps.report("pull", "running", f"Pulling {count}")
    merged = run_git(root, "merge", "--ff-only", "--quiet", remote, timeout=MERGE_TIMEOUT_S)
    # Runs after a failed merge too: a file missing for any reason goes back.
    restored, kept_aside = _restore_kept(root, stash, live) if stash else ([], [])
    if stash and not kept_aside:
        shutil.rmtree(stash, ignore_errors=True)
    sha = run_git(root, "rev-parse", "--short", "HEAD")
    if kept_aside:
        reason = f"could not put back {', '.join(kept_aside)}; a copy is kept in {stash}"
        logger.warning("⚠️ update pull: %s", reason)
        recovery = f"copy {', '.join(kept_aside)} from {stash} back into the app's folder"
        steps.report("pull", "failed", f"Pulling {count} left a file aside", reason=reason, recovery=recovery)
        return {"state": "kept-aside", "reason": reason, "sha": sha.out if sha.ok else None,
                "restored": restored, "kept_aside": kept_aside, "stash": str(stash),
                "recovery": recovery, "steps": steps.snapshot()}
    if not merged.ok:
        logger.warning("⚠️ update pull failed: %s", merged.reason)
        steps.report("pull", "failed", f"Pulling {count} failed", reason=merged.reason, recovery=TERMINAL_PULL)
        # state-literal-exempt: the Pull's own answer, read by page-foot's restart-sheet.js
        return {"state": "failed", "reason": merged.reason, "recovery": TERMINAL_PULL, "steps": steps.snapshot()}
    steps.report("pull", "done", f"Pulled {count}, now at {sha.out if sha.ok else 'an unknown commit'}")
    logger.info("ℹ️ update pulled %s commit(s) onto %s", check["behind"], check["branch"])
    for path in restored:
        logger.info("ℹ️ update kept %s, which the pull stops tracking", path)
    installed: list[str] = []
    pin = _helpers_pin(root)
    if pin and pin != pin_before:
        problem = _install_moved_pin(pin, steps)
        if problem:
            # state-literal-exempt: the Pull's own answer, read by page-foot's restart-sheet.js
            return {"state": "failed", "reason": f"the new code is here, but its shared helpers did not install: {problem}",
                    "recovery": INSTALL_RECOVERY, "steps": steps.snapshot()}
        installed.append(pin)
    return {"state": "pulled", "sha": sha.out if sha.ok else None, "pulled": check["behind"], "restored": restored,
            "installed": installed, "steps": steps.snapshot()}


# --- the packages an update needs, installed before the app starts again ---

# A judged value: room for a large wheel on a slow link. The restart waits
# while pip runs, so a hung install must end.
INSTALL_TIMEOUT_S = 300
# Offline, pip's own defaults spend minutes on retries before it gives up.
_PIP_NETWORK_ARGS = ("--retries", "1", "--timeout", "15")
_DETAIL_LINES = 6

#: ``ok``: everything already matches. ``installed``: something did not, and pip
#: put it right. ``skipped``: not this checkout's own environment. ``failed``:
#: pip failed, or the check itself could not be made.
SyncState = Literal["ok", "installed", "skipped", "failed"]
SYNC_OK: SyncState = "ok"
SYNC_INSTALLED: SyncState = "installed"
SYNC_SKIPPED: SyncState = "skipped"
SYNC_FAILED: SyncState = "failed"

#: Installs requirement lines; pip's exit code and what it printed.
Installer = Callable[[list[str]], tuple[int, str]]


@dataclass(frozen=True)
class SyncResult:
    state: SyncState
    #: Everything known about the ending, for the log.
    detail: str = ""
    #: The packages pip was asked for, as ``change_label`` names them; empty when it was given the whole file.
    packages: tuple[str, ...] = ()
    #: One line saying why it failed, for the page.
    reason: str = ""
    #: The one of ``packages`` the failure names; empty when pip's answer names none of them.
    package: str = ""


def _requirement(line: str) -> Any:
    """``line`` parsed by ``packaging``, or by pip's bundled copy when the app does not install its own."""
    try:
        module = importlib.import_module("packaging.requirements")
    except ModuleNotFoundError:
        module = importlib.import_module("pip._vendor.packaging.requirements")
    return module.Requirement(line)


def _wheel_names() -> Any:
    """The wheel file name parser, from the same place as :func:`_requirement`."""
    try:
        return importlib.import_module("packaging.utils")
    except ModuleNotFoundError:
        return importlib.import_module("pip._vendor.packaging.utils")


def _requirement_lines(text: str) -> list[str]:
    lines = [raw.split(" #", 1)[0].strip() for raw in text.splitlines()]
    return [line for line in lines if line and not line.startswith("#")]


def _wheel_version(url: str) -> Optional[str]:
    """The version a pinned URL names: in its wheel's file name, or in the release tag of a ``git+`` pin."""
    tag = re.search(r"^git\+.*@[a-z][a-z-]*-v(\d+\.\d+\.\d+)(?:#|$)", url)
    if tag:
        return tag[1]
    utils = _wheel_names()
    try:
        return str(utils.parse_wheel_filename(url.split("#", 1)[0].rsplit("/", 1)[-1])[1])
    except utils.InvalidWheelFilename:
        return None


def package_label(line: str) -> str:
    """A requirement line as a person reads it: ``name 1.2.0`` for a pin, else ``name >=1.2``."""
    req = _requirement(line)
    if req.url is not None:
        version = _wheel_version(req.url)
        return f"{req.name} {version}" if version else str(req.name)
    spec = str(req.specifier)
    if spec.startswith("==") and "," not in spec:
        spec = spec[2:]
    return f"{req.name} {spec}".strip()


def change_label(line: str) -> str:
    """What installing ``line`` changes: ``name 1.2.0 → 1.3.0``, or ``name 1.3.0 (new)``."""
    name, label = _requirement(line).name, package_label(line)
    try:
        installed = metadata.version(name)
    except metadata.PackageNotFoundError:
        return f"{label} (new)"
    wanted = label[len(name):].strip()
    return f"{name} {installed} → {wanted}" if wanted else f"{name} {installed}"


def _url_matches(dist: metadata.Distribution, url: str) -> bool:
    """A pinned wheel or release tag matches on its version; any other URL only when pip installed from it."""
    version = _wheel_version(url)
    if version is not None:
        return dist.version == version
    return bool(json.loads(dist.read_text("direct_url.json") or "{}").get("url") == url)


def _extras_met(dist: metadata.Distribution, extras: list[str]) -> bool:
    """Whether the packages ``extras`` pull in are installed too."""
    for line in dist.requires or []:
        child = _requirement(line)
        if child.marker is None or child.marker.evaluate({"extra": ""}):
            continue
        if any(child.marker.evaluate({"extra": extra}) for extra in extras):
            child.marker = None
            if not _is_met(str(child)):
                return False
    return True


def _is_met(line: str) -> bool:
    req = _requirement(line)
    if req.marker is not None and not req.marker.evaluate():
        return True
    try:
        dist = metadata.distribution(req.name)
    except metadata.PackageNotFoundError:
        return False
    if req.url is not None:
        met = _url_matches(dist, req.url)
    else:
        met = bool(req.specifier.contains(dist.version, prereleases=True))
    return met and _extras_met(dist, sorted(req.extras))


def _unmet(text: str) -> list[str]:
    """The lines of a requirements text that what is installed does not satisfy."""
    importlib.invalidate_caches()
    return [line for line in _requirement_lines(text) if not _is_met(line)]


def packages_to_install(text: str) -> list[str]:
    """The packages a sync against this requirements text would install, as :func:`change_label` names them."""
    return [change_label(line) for line in _unmet(text)]


def helpers_behind_pin(root: Path) -> Optional[str]:
    """How the installed ``fleet-helpers`` falls short of the pin in ``root``'s requirements; None when it does not.

    A newer install is not behind. A pin that names no version cannot be compared, and the log says so.
    """
    pin = _helpers_pin(root)
    if pin is None:
        return None
    req = _requirement(pin.split(" #", 1)[0])
    try:
        installed = metadata.version(req.name)
    except metadata.PackageNotFoundError:
        return f"{req.name} is pinned and not installed"
    exact = re.fullmatch(r"==([\d.]+)", str(req.specifier))
    wanted = _wheel_version(req.url) if req.url is not None else exact[1] if exact else None
    if wanted is None:
        logger.warning("⚠️ the %s pin names no version, so whether %s is new enough is unknown", req.name, installed)
        return None
    parse = _wheel_names().Version
    return f"{req.name} {installed} is installed and {wanted} is pinned" if parse(installed) < parse(wanted) else None


def _python() -> str:
    """The console interpreter beside this one: a tray and its children run under ``pythonw``."""
    console = Path(sys.executable).with_name("python.exe")
    return str(console) if console.exists() else sys.executable


def run_pip(lines: list[str]) -> tuple[int, str]:
    """Hand ``lines`` to pip; its exit code and what it printed."""
    done = subprocess.run(
        [_python(), "-m", "pip", "install", "--disable-pip-version-check", "--no-input",
         *_PIP_NETWORK_ARGS, *lines],
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        text=True, encoding="utf-8", errors="replace", timeout=INSTALL_TIMEOUT_S,
        creationflags=_NO_WINDOW, check=False,
    )
    return done.returncode, (done.stdout or "").strip()


def _pip_reason(code: int, output: str) -> str:
    """pip's own last error line, without its prefix; the exit code when it printed none."""
    # A failed build ends in a lowercase ``error:``, everything else in ``ERROR:``.
    errors = [line.strip()[len("ERROR:"):].strip() for line in output.splitlines()
              if line.strip().upper().startswith("ERROR:")]
    return errors[-1] if errors else f"pip exited {code}"


def owns_environment(project_root: Path) -> bool:
    """Whether the running interpreter's environment really sits inside ``project_root``."""
    return Path(sys.prefix).resolve().parent == project_root.resolve()


def _blamed(lines: list[str], packages: tuple[str, ...], output: str) -> str:
    """The package pip's error lines name, as ``packages`` spells it; '' when they name none of them."""
    if len(packages) == 1:
        return packages[0]

    def spelled(text: str) -> str:
        return re.sub(r"[-_.]+", "-", text).lower()

    errors = spelled("\n".join(line for line in output.splitlines() if "error" in line.lower()))
    for line, package in zip(lines, packages):
        # Bounded on both sides, so ``requests`` is not blamed for ``requests-oauthlib``.
        if re.search(rf"(?<![a-z0-9-]){re.escape(spelled(_requirement(line).name))}(?![a-z0-9]|-[a-z])", errors):
            return package
    return ""


def _install_lines(
    requirements: Path, lines: list[str], packages: tuple[str, ...], install: Installer,
) -> SyncResult:
    """Run pip for ``lines`` and check the result; with no ``packages``, for the whole file."""
    wanted = ", ".join(packages) or f"everything in {requirements.name}"

    def failed(reason: str, detail: str, package: str = "") -> SyncResult:
        return SyncResult(SYNC_FAILED, detail, packages, reason, package)

    try:
        code, output = install(lines)
    except subprocess.TimeoutExpired:
        reason = f"pip did not finish within {INSTALL_TIMEOUT_S}s"
        return failed(reason, f"{reason} installing {wanted}")
    if code != 0:
        tail = "\n".join(output.splitlines()[-_DETAIL_LINES:])
        return failed(_pip_reason(code, output), f"pip exited {code} installing {wanted}: {tail}",
                      _blamed(lines, packages, output))
    # The whole file went to pip because its lines cannot be compared, so pip's own answer is the check.
    left = _unmet(requirements.read_text(encoding="utf-8")) if packages else []
    if left:
        names = [package_label(line) for line in left]
        reason = f"pip reported success but these are still not met: {', '.join(names)}"
        return failed(reason, reason, names[0] if len(names) == 1 else "")
    return SyncResult(SYNC_INSTALLED, wanted, packages)


def sync_requirements(
    requirements: Path,
    install: Optional[Installer] = None,
    on_install: Optional[Callable[[list[str]], None]] = None,
) -> SyncResult:
    """Install what ``requirements`` asks for and the environment lacks. Never raises.

    ``on_install`` is told the packages just before pip runs (none when pip
    gets the whole file), and is not called when there is nothing to install.
    """
    if not owns_environment(requirements.parent):
        return SyncResult(SYNC_SKIPPED, "this environment belongs to another checkout")
    if not requirements.is_file():
        return SyncResult(SYNC_OK, "no requirements file")
    try:
        lines = _unmet(requirements.read_text(encoding="utf-8"))
        packages = tuple(change_label(line) for line in lines)
        if not lines:
            return SyncResult(SYNC_OK)
    except Exception as exc:  # noqa: BLE001 -- `-r`, an index option or a broken package record: pip can still read the file
        logger.warning("⚠️ requirements could not be compared, pip gets the whole file: %s: %s", type(exc).__name__, exc)
        lines, packages = ["-r", str(requirements)], ()
    try:
        if on_install is not None:
            on_install(list(packages))
        return _install_lines(requirements, lines, packages, install or run_pip)
    except Exception as exc:  # noqa: BLE001 -- pip that cannot start is a failed install, reported like any other
        logger.warning("⚠️ package install failed to run: %s: %s", type(exc).__name__, exc)
        reason = f"the install could not run ({type(exc).__name__}: {exc})"
        return SyncResult(SYNC_FAILED, reason, packages, reason)


def _sync_after_terminal_pull(root: Path, answer: dict[str, Any]) -> dict[str, Any]:
    """The terminal pull's own install: nothing else runs one before a restart typed by hand."""
    result = sync_requirements(root / "requirements.txt")
    if result.state == SYNC_FAILED:
        blamed = f"{result.package}: " if result.package else ""
        # state-literal-exempt: the Pull's own answer, as pull_update spells it
        return dict(answer, state="failed", recovery=INSTALL_RECOVERY,
                    reason=f"the new code is here, but its packages did not install: {blamed}{result.reason}")
    return dict(answer, installed=[*answer["installed"], *result.packages])


def terminal_pull(root: Path) -> int:
    """The Pull from a terminal: fetch, :func:`pull_update`, install; prints the answer, exit 0 only on ``pulled``."""
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s", stream=sys.stderr)
    check = inspect_update(root, fetch=True)
    if check["state"] == "behind":
        answer = pull_update(root)
        # state-literal-exempt: the Pull's own answer, as pull_update spells it
        if answer["state"] == "pulled":
            answer = _sync_after_terminal_pull(root, answer)
    else:
        detail = f": {check['reason']}" if check.get("reason") else ""
        answer = dict(check, state="refused", reason=f"the checkout is {check['state']}{detail}")
        recovery = _state_recovery(check)
        if recovery:
            answer["recovery"] = recovery
    sys.stdout.write(json.dumps(answer, indent=2) + "\n")
    return 0 if answer["state"] == "pulled" else 1


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if args != ["pull"]:
        sys.stderr.write("usage: python -m src.self_update pull\n")
        return 2
    return terminal_pull(Path.cwd())


if __name__ == "__main__":
    sys.exit(main())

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

Every git call runs with ``GIT_OPTIONAL_LOCKS=0``, no prompt, no console and a
timeout; a held index lock is reported, never removed.

``src/self_restart.py`` mounts these behind ``POST /api/restart/check`` and
``/pull`` and the startup check. This module is the deployed Pull every later
update arrives through, so it imports nothing but the standard library: the
untrack pull ratchet (docs/untrack-pull-ratchet.md) loads it by path from the
target branch and replays a branch's untrack against it.

Vendor-verbatim: adopters copy this file byte-identical into their own
``src/`` (manifest key ``self_update``). Python 3.9 stays supported:
``Optional[X]`` not ``X | None``.
"""

import json
import logging
import os
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Sequence
from dataclasses import dataclass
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


def pull_update(root: Path, restart_running: bool = False) -> dict[str, Any]:
    """Fast-forward to the fetched remote default branch, or say why not.

    Answers ``pulled`` (with the new short SHA, and ``restored``: the live
    files the range stops tracking, kept and put back), ``refused`` (nothing
    was changed), ``failed`` (git refused the merge itself, reported as is) or
    ``kept-aside`` (the merge landed but a live file it untracked could not be
    put back; its copy stays in ``stash``). Every answer but ``pulled`` names
    its next step in ``recovery``, absent only when there is nothing to do.
    """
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
    merged = run_git(root, "merge", "--ff-only", "--quiet", remote, timeout=MERGE_TIMEOUT_S)
    # Runs after a failed merge too: a file missing for any reason goes back.
    restored, kept_aside = _restore_kept(root, stash, live) if stash else ([], [])
    if stash and not kept_aside:
        shutil.rmtree(stash, ignore_errors=True)
    sha = run_git(root, "rev-parse", "--short", "HEAD")
    if kept_aside:
        reason = f"could not put back {', '.join(kept_aside)}; a copy is kept in {stash}"
        logger.warning("⚠️ update pull: %s", reason)
        return {"state": "kept-aside", "reason": reason, "sha": sha.out if sha.ok else None,
                "restored": restored, "kept_aside": kept_aside, "stash": str(stash),
                "recovery": f"copy {', '.join(kept_aside)} from {stash} back into the app's folder"}
    if not merged.ok:
        logger.warning("⚠️ update pull failed: %s", merged.reason)
        # state-literal-exempt: the Pull's own answer, read by page-foot's restart-sheet.js
        return {"state": "failed", "reason": merged.reason, "recovery": TERMINAL_PULL}
    logger.info("ℹ️ update pulled %s commit(s) onto %s", check["behind"], check["branch"])
    for path in restored:
        logger.info("ℹ️ update kept %s, which the pull stops tracking", path)
    return {"state": "pulled", "sha": sha.out if sha.ok else None, "pulled": check["behind"], "restored": restored}


def terminal_pull(root: Path) -> int:
    """The Pull from a terminal: fetch, then :func:`pull_update`; prints its answer, exit 0 only on ``pulled``."""
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s", stream=sys.stderr)
    check = inspect_update(root, fetch=True)
    if check["state"] == "behind":
        answer = pull_update(root)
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

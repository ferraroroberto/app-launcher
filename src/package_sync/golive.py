"""Make a merged runtime bump live: pull it, install it, run the repo's restart, confirm the commit.

:func:`sweep` walks the repos that pin a runtime package and are not live on their base's pin.
Each goes through the Packages preflight (clean checkout on its base, no session mid-turn), a
guarded fast-forward, an install into its ``.venv``, and, where its app is running, its own
``tray.bat --restart``, proven by a new process serving the checkout's commit
(``src/restart_check.py``). Nothing is stopped from here in any other way.

A repo whose ``.fleet.toml`` package table says ``restart_confirm = true`` is left alone. Every
outcome is journalled with its reason. A failed or unconfirmed one is not tried again for the
same pin, and a restart that did not serve the new commit sends an alert naming the bump. This
app's own restart ends the process doing it, so it runs detached (``python -m
src.package_sync.golive <spec>``).
"""

from __future__ import annotations

import json
import logging
import subprocess
import sys
import threading
from dataclasses import dataclass, replace
from functools import lru_cache, partial
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence

from src import git_upstream, restart_check, runtime_files
from src.build_info import resolve_git_sha
from src.notifications import build_telegram_notifier_from_config
from src.package_sync import journal, live, preflight
from src.package_sync.move import Context, child_env
from src.package_sync.origin import base_of, listed_pin
from src.package_sync.pins import SourceError, pinned, released_versions, version
from src.package_sync.repos import PinnedRepo
from src.package_sync.restart import RestartError, install_requirements
from src.runtime_data import runtime_data_dir
from src.subprocess_flags import NO_WINDOW

logger = logging.getLogger(__name__)

#: Held while a sweep moves checkouts, so a package sync run does not start over it.
LOCK = threading.Lock()

KIND = "go-live"
#: ``skipped`` is tried again on the next sweep; ``manual`` is the owner's step; the rest end the attempt.
DONE, SKIPPED, MANUAL, FAILED, UNKNOWN, HANDOFF = "live", "skipped", "manual", "failed", "unknown", "restarting"
_NO_RETRY = (FAILED, UNKNOWN, HANDOFF)


@dataclass(frozen=True)
class Outcome:
    outcome: str
    reason: str
    alert: bool = False  # a restart ran and did not serve the new commit


def last_attempts(entries: Sequence[Dict[str, Any]]) -> Dict[tuple, Dict[str, Any]]:
    """The latest go-live journal line per ``(repo id, package, target version)``."""
    return {(e.get("repo"), e.get("package"), e.get("to")): e for e in entries if e.get("kind") == KIND}


def _record(row: PinnedRepo, was: str, pin: str, out: Outcome, path: Optional[Path]) -> None:
    journal.append({"kind": KIND, "repo": row.id, "name": row.name, "package": row.package.name,
                    "from": was, "to": pin, "outcome": out.outcome, "reason": out.reason}, path)


def _bump(row_name: str, package: str, was: str, pin: str) -> str:
    return f"{row_name}: {package} {was or 'unknown release'} \u2192 {pin}"


def send_alert(cfg: Any, bump: str, reason: str) -> None:
    logger.error("❌ package go-live: %s: %s", bump, reason)
    build_telegram_notifier_from_config(cfg).notify(f"⚠️ Package bump not live: {bump}", reason, "error")


def restart_app(root: Path, port: int, version_path: str, env: Dict[str, str]) -> Outcome:
    """The checkout's own ``tray.bat --restart``, passed only by a new process serving its HEAD."""
    probe = partial(restart_check.fetch_version, path=version_path)
    code = restart_check.restart(
        port, tray_bat=root / "tray.bat", version_path=version_path,
        run=partial(subprocess.run, env=env),
        verify_fn=partial(restart_check.verify, fetch=probe, head_sha=resolve_git_sha(root)),
    )
    if code == restart_check.EXIT_OK:
        return Outcome(DONE, "restarted; the app serves the new commit")
    if code == restart_check.EXIT_NOT_CONFIRMED:
        return Outcome(UNKNOWN, "restarted, but that the app serves the new commit is not confirmed", alert=True)
    return Outcome(FAILED, "the restart did not bring up the new commit", alert=True)


def spawn_self_restart(spec: Dict[str, Any], root: Path) -> None:
    """Start :func:`main` outside this app's process tree, which its own restart kills."""
    folder = runtime_data_dir("app-launcher") / "package-go-live"
    runtime_files.make_dirs(folder)
    path = folder / "spec.json"
    runtime_files.save_text(path, json.dumps(spec))
    argv = [sys.executable, "-m", "src.package_sync.golive", str(path)]
    quiet = {"cwd": str(root), "stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL,
             "stderr": subprocess.DEVNULL, "close_fds": True, "creationflags": NO_WINDOW}
    if sys.platform == "win32":
        # A string, not a list: ``start`` takes its window title as a bare ``""``.
        subprocess.Popen('cmd.exe /c start "" /b ' + subprocess.list2cmdline(argv), **quiet)
    else:
        subprocess.Popen(argv, start_new_session=True, **quiet)


def _pull(row: PinnedRepo, base: str) -> str:
    """Bring a base that is behind ``origin`` level; empty, or why it could not be."""
    if not git_upstream.has_origin(row.path):
        return ""
    counts = git_upstream.ahead_behind(row.path, base)
    if counts is None:
        return f"the local {base} could not be compared with origin's"
    ahead, behind = counts
    if not behind:
        return ""
    if ahead:
        return f"local {base} is behind origin and has commits of its own"
    moved = git_upstream.guarded_fast_forward(row.path, f"refs/remotes/origin/{base}")
    if not moved.ok:
        return f"local {base} could not be fast-forwarded ({moved.detail})"
    if moved.kept_aside:
        return f"files the pull untracks were not put back: {', '.join(moved.kept_aside)} (copies in {moved.stash})"
    return ""


def go_live(
    row: PinnedRepo,
    pin: str,
    ctx: Context,
    app: live.App,
    *,
    was: str = "",
    restart: Callable[[Path, int, str, Dict[str, str]], Outcome] = restart_app,
    spawn: Callable[[Dict[str, Any], Path], None] = spawn_self_restart,
) -> Outcome:
    """One repo onto ``pin``; ``app`` is its app as it was before anything moved."""
    if row.settings.error:
        return Outcome(SKIPPED, row.settings.error)
    if row.settings.restart_confirm:
        return Outcome(MANUAL, "its restart needs your confirmation, so it is left to you")
    base = base_of(row)
    verdict = preflight.check(row.path, base, ctx.sessions(), ctx.processes, runtime=True)
    if verdict.skip:
        return Outcome(SKIPPED, verdict.skip)
    why = _pull(row, base)
    if why:
        return Outcome(SKIPPED, why)
    try:
        here = pinned(row.package, (row.path / row.settings.requirements).read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError):
        return Outcome(SKIPPED, "its requirements could not be read")
    if here != pin:
        return Outcome(SKIPPED, f"the checkout pins {here or 'no version'}, not {pin}")
    if live.installed_release(row)[0] != pin:
        try:
            install_requirements(row, ctx)
        except RestartError as exc:
            return Outcome(FAILED, str(exc))
        release, _, why = live.installed_release(row)
        if release != pin:
            return Outcome(FAILED, why or f"the install left {release}, not {pin}")
    if app.since is not None:  # a passing script may have ended: ask again with the release in place
        app = live.app_of(row, live.listening_ports(), ctx.processes)
        if app.since is not None and live.assess(row, pin, app).state == live.LIVE:
            return Outcome(DONE, "installed; nothing running from it predates the install, so nothing to restart")
    if app.state == "none":
        return Outcome(DONE, "installed; its app is not running, so nothing to restart")
    if app.state != "served":
        return Outcome(MANUAL, f"installed; restart it yourself: {app.why}")
    if sys.platform != "win32" or not (row.path / "tray.bat").is_file():
        return Outcome(MANUAL, "installed; it has no tray.bat restart here, so restart it yourself")
    # The install took a while: a session may have started a turn since.
    busy = preflight.busy(row.path, ctx.sessions())
    if busy:
        return Outcome(SKIPPED, f"installed, not restarted yet: {busy}")
    if ctx.own_root is not None and row.path.resolve() == ctx.own_root.resolve():
        spawn({"repo": row.id, "name": row.name, "package": row.package.name, "from": was, "to": pin,
               "root": str(row.path), "port": app.port, "version_path": app.version_path}, row.path)
        return Outcome(HANDOFF, "installed; this app is restarting itself")
    return restart(row.path, app.port, app.version_path, child_env(ctx))


def _candidate(row: PinnedRepo, cwd: Path) -> str:
    """The base's pin, with ``origin`` fetched when a newer release than the installed one exists."""
    try:
        found = released_versions(row.package, row.source, cwd)
    except SourceError:
        found = []
    release = live.installed_release(row)[0]
    if found and release and version(release) < version(found[-1]) and git_upstream.has_origin(row.path):
        fetched = git_upstream.fetch(row.path)
        if not fetched.ok:
            logger.warning("⚠️ package go-live: %s: origin not fetched (%s)", row.name, fetched.error)
    return listed_pin(row)[0]


def sweep(
    rows: Sequence[PinnedRepo],
    ctx: Context,
    cwd: Path,
    cfg: Any,
    *,
    alert: Callable[[Any, str, str], None] = send_alert,
    **steps: Any,
) -> List[Outcome]:
    """Take every runtime row that is not live onto its base's pin, one at a time; the own app last."""
    own = ctx.own_root.resolve() if ctx.own_root is not None else None
    runtime = sorted((r for r in rows if r.package.runtime), key=lambda r: r.path.resolve() == own)
    attempts = last_attempts(journal.read(ctx.journal_file))
    ports = live.listening_ports() if runtime else None
    processes = lru_cache(maxsize=1)(ctx.processes)  # for reading the state; a move asks again
    done: List[Outcome] = []
    for row in runtime:
        try:
            pin = _candidate(row, cwd)
            app = live.app_of(row, ports, processes)
            state = live.assess(row, pin, app)
            # Only a known gap is acted on: an unreadable fact is shown, not guessed at.
            if state.state != live.BEHIND:
                continue
            prior = attempts.get((row.id, row.package.name, pin))
            if prior and prior.get("outcome") in _NO_RETRY:
                continue
            # Restarted for this pin already with the release in place: a reading that still says
            # behind must not restart the app again every sweep.
            if prior and prior.get("outcome") == DONE and state.installed == pin:
                continue
            out = go_live(replace(row), pin, ctx, app, was=state.installed, **steps)
        except Exception as exc:  # noqa: BLE001 -- one repo must not stop the others
            logger.exception("❌ package go-live: %s stopped", row.name)
            out, pin, state = Outcome(FAILED, f"{type(exc).__name__}: {exc}"), row.pinned, None
        was = state.installed if state else ""
        # A repeated skip or manual step says nothing new.
        prior = attempts.get((row.id, row.package.name, pin))
        if not prior or (prior.get("outcome"), prior.get("reason")) != (out.outcome, out.reason):
            _record(row, was, pin, out, ctx.journal_file)
            logger.info("ℹ️ package go-live: %s: %s (%s)",
                        _bump(row.name, row.package.name, was, pin), out.outcome, out.reason)
        if out.alert:
            alert(cfg, _bump(row.name, row.package.name, was, pin), out.reason)
        done.append(out)
    return done


def main(argv: Optional[Sequence[str]] = None) -> int:
    """The detached half of this app's own restart: restart, journal, alert on a miss."""
    from src.webapp_config import load_webapp_config

    logging.basicConfig(level=logging.INFO)
    spec = json.loads(Path((argv or sys.argv[1:])[0]).read_text(encoding="utf-8"))
    ctx = Context(sessions=lambda: None)
    out = restart_app(Path(spec["root"]), int(spec["port"]), spec["version_path"], child_env(ctx))
    journal.append({"kind": KIND, "repo": spec["repo"], "name": spec["name"], "package": spec["package"],
                    "from": spec["from"], "to": spec["to"], "outcome": out.outcome, "reason": out.reason})
    if out.alert:
        send_alert(load_webapp_config(), _bump(spec["name"], spec["package"], spec["from"], spec["to"]), out.reason)
    return 0 if out.outcome == DONE else 1


if __name__ == "__main__":
    raise SystemExit(main())

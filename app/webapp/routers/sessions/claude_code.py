"""Coding-tab endpoints that are about a *project row* rather than a session.

Favorites, the per-project git status the tiles colour themselves from, and
the row's ``⋯`` project menu — VS Code, the changes panel and its discard,
Explorer — none of which spawn or track a PTY session.
"""

from __future__ import annotations

import asyncio
import functools
import logging
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from fastapi import APIRouter, HTTPException, Request

from app.webapp.hot_poll import start_or_join
from app.webapp.route_pools import OUTBOUND, SESSION_FILES, run_on
from app.webapp.routers._helpers import maybe_json
from src import git_upstream
from src.launching.vscode_workspace import (
    ensure_workspace_file,
    is_vscode_installed,
    open_workspace,
)
from src.progress.run_tracker import RunProgress
from src.registry import load_registry
from src.request_timing import TimedExecutor
from src.safe_files.safe_redact import redact
from src.scanner import ProjectDir, git_status, scan_project_dirs
from src.session_view.files.git_changes import (
    file_diff,
    is_git_repo,
    list_changes,
    open_folder,
)
from src.session_view.files.git_discard import discard_changes
from src.webapp_config import WebappConfig, update_webapp_config

router = APIRouter()
slow_logger = logging.getLogger("launcher.slowreq")


def _project_or_404(request: Request, project_id: str) -> ProjectDir:
    """Resolve a Coding-row project id through the same scan the tiles use.

    The row's actions (VS Code, changes, folder) all take the scanner slug,
    never a path from the browser — the directory comes from the scan.
    """
    cfg: WebappConfig = request.app.state.webapp_config
    projects = scan_project_dirs(Path(cfg.projects_dir), list(cfg.projects_ignore))
    project = next((p for p in projects if p.id == project_id), None)
    if project is None:
        raise HTTPException(status_code=404, detail=f"unknown project: {project_id}")
    return project


@router.post("/api/claude-code/favorites")
async def toggle_favorite(request: Request) -> Dict[str, Any]:
    """Star/unstar a coding project.

    Body: ``{"id": "<scanner-slug>", "favorite": true|false}``. Membership in
    ``coding_favorites`` is set idempotently — favoriting an already-favorite
    (or unfavoriting an absent) id is a no-op that still returns 200 — so a
    double-tap from the phone can't corrupt the list. Persisted to
    webapp_config and mirrored back into ``app.state`` so the next ``/api/apps``
    render reflects it without a reload.
    """
    body = await maybe_json(request)
    project_id = str(body.get("id") or "").strip()
    if not project_id:
        raise HTTPException(status_code=400, detail="missing project id")
    favorite = bool(body.get("favorite"))

    cfg: WebappConfig = request.app.state.webapp_config
    # Preserve order, drop dupes — the list is the user's, kept tidy.
    favorites = [f for f in cfg.coding_favorites if f != project_id]
    if favorite:
        favorites.append(project_id)

    new_cfg = update_webapp_config(coding_favorites=favorites)
    request.app.state.webapp_config = new_cfg
    return {"ok": True, "coding_favorites": new_cfg.coding_favorites}


@router.post("/api/claude-code/vscode/{project_id}")
async def open_project_in_vscode(project_id: str, request: Request) -> Dict[str, Any]:
    """Open a Coding project in the local VS Code.

    Resolves the project's sibling ``<name>.code-workspace`` under
    ``projects_dir``, creating it with a minimal one-folder shape when it
    doesn't exist yet, then hands it to the ``code`` CLI. Nothing is tracked
    afterwards — VS Code is its own top-level app, not a launcher-managed
    session, so there is no PID to stop and no Running-sessions row.

    A **local-machine** action, like every other Coding-tab launch: the editor
    opens on the PC the launcher runs on, not on the phone that tapped it.
    """
    cfg: WebappConfig = request.app.state.webapp_config
    project = _project_or_404(request, project_id)
    # Re-checked server-side rather than trusted from the greyed-out button:
    # the SPA's `available` flag is a poll-old snapshot, and the 503 names the
    # real reason instead of surfacing a spawn failure as a generic 500.
    if not is_vscode_installed():
        raise HTTPException(status_code=503, detail="the 'code' CLI is not on PATH")
    try:
        workspace, created = await run_on(SESSION_FILES,
            ensure_workspace_file, Path(cfg.projects_dir), project.name
        )
        pid = await run_on(OUTBOUND, open_workspace, workspace)
    except OSError as exc:
        raise HTTPException(
            status_code=500, detail=f"could not open VS Code: {redact(exc)}"
        ) from exc
    return {"ok": True, "workspace": str(workspace), "created": created, "pid": pid}


@router.get("/api/claude-code/changes/{project_id}")
async def project_changes(project_id: str, request: Request) -> Dict[str, Any]:
    """The working-tree file list behind the row menu's *Show changes*.

    Read-only and on demand — never folded into the 120 s ``git-status``
    poll, whose payload stays a cheap ``dirty`` bool per project. A folder
    that isn't a git repository answers 409 so the SPA can say so inline
    instead of showing an empty list.
    """
    project = _project_or_404(request, project_id)
    if not is_git_repo(project.project_dir):
        raise HTTPException(status_code=409, detail="not a git repository")
    changes = await run_on(OUTBOUND, list_changes, project.project_dir)
    # `dir` lets the panel name a live session working in this folder before
    # a discard; the browser never sends it back.
    return {"id": project.id, "name": project.name, "dir": str(project.project_dir), **changes.to_dict()}


@router.get("/api/claude-code/changes/{project_id}/diff")
async def project_file_diff(project_id: str, request: Request, path: str = "") -> Dict[str, Any]:
    """One file's unified diff for the accordion viewer.

    ``path`` is a repo-relative path the ``changes`` payload handed out;
    anything else — absolute, ``..``, a symlink out of the tree — is 400,
    checked in :func:`src.session_view.files.git_changes.safe_relative_path` before git sees it.
    """
    project = _project_or_404(request, project_id)
    if not is_git_repo(project.project_dir):
        raise HTTPException(status_code=409, detail="not a git repository")
    try:
        result = await run_on(OUTBOUND, file_diff, project.project_dir, path)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=f"bad path: {exc}") from exc
    except OSError as exc:
        raise HTTPException(status_code=500, detail=redact(exc)) from exc
    return result.to_dict()


# The most paths one discard takes: far more than a panel ever lists, low
# enough that a malformed body can't queue an unbounded git run.
_DISCARD_MAX_PATHS = 5000


@router.post("/api/claude-code/changes/{project_id}/discard")
async def project_discard(project_id: str, request: Request) -> Dict[str, Any]:
    """Discard the changes of the files the panel's confirmation named.

    Body: ``{"paths": ["a.txt", ...]}``, the exact list the owner confirmed
    (never "everything", so a file that appeared after the panel was drawn is
    left alone). Passkey-gated like the other working-tree writers. A bad
    path is 400 and nothing is touched; a file git or the Recycle Bin refused
    comes back in ``failed`` beside the ones that were done.
    """
    project = _project_or_404(request, project_id)
    if not is_git_repo(project.project_dir):
        raise HTTPException(status_code=409, detail="not a git repository")
    body = await maybe_json(request)
    paths = body.get("paths") if isinstance(body, dict) else None
    if (not isinstance(paths, list) or not paths or len(paths) > _DISCARD_MAX_PATHS
            or not all(isinstance(p, str) for p in paths)):
        raise HTTPException(status_code=400, detail="paths must be a non-empty list of strings")
    try:
        result = await run_on(OUTBOUND, discard_changes, project.project_dir, paths)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=f"bad path: {exc}") from exc
    return result.to_dict()


@router.post("/api/claude-code/folder/{project_id}")
async def open_project_folder(project_id: str, request: Request) -> Dict[str, Any]:
    """Open the project directory in Windows Explorer on the PC.

    A local-machine action like the VS Code route above: Explorer opens on
    the launcher host, not the phone. Nothing is tracked afterwards. A host
    without Explorer answers 503 with the reason.
    """
    project = _project_or_404(request, project_id)
    try:
        pid = await run_on(OUTBOUND, open_folder, project.project_dir)
    except OSError as exc:
        raise HTTPException(status_code=503, detail=f"could not open folder: {redact(exc)}") from exc
    return {"ok": True, "path": str(project.project_dir), "pid": pid}


# The git-status fan-out's own threads. One git_status per repo on the
# loop's default executor filled it, so every other to_thread caller
# (/api/version, sessions, config writes) queued behind a fleet-wide scan.
# Each worker runs its repo's git calls one after another, so the worker count
# is the most git processes the scan ever has alive at once: two keeps a
# fleet-wide scan from crowding the CPU beside the session polls, and the
# scan is served from its cache while it runs, so a slower scan costs no wait.
GIT_STATUS_MAX_CONCURRENT_GIT = 2
_GIT_STATUS_POOL = TimedExecutor("git-status", max_workers=GIT_STATUS_MAX_CONCURRENT_GIT)


# Overlapping calls share scans, and never a stale one: a call that
# arrives while a scan runs waits for the NEXT scan, which every call from
# that window shares, so each caller sees git state from at or after its own
# arrival. At most two scans per key exist: the running one and one queued.
# (Joining the running scan instead served a scan begun before the caller's
# change: a repo dirtied just before a page load read as clean.) The
# start/settle mechanics behind this are shared with hot_poll.HotPoll's own
# single-flight queuing — see hot_poll.start_or_join, the one copy.
_GIT_STATUS_RUNNING: Dict[Tuple[str, Tuple[str, ...]], "asyncio.Future[Dict[str, Any]]"] = {}
_GIT_STATUS_NEXT: Dict[Tuple[str, Tuple[str, ...]], "asyncio.Future[Dict[str, Any]]"] = {}


# Served from memory as is while younger than this; the SPA's ~120 s poll and
# every page-load boot read it without spawning git. An older answer is still
# served at once (its age labelled in the SPA) while one scan refreshes it, so
# a phone that opens the app after idle never waits on git.
GIT_STATUS_FRESH_S = 10.0
# A scan this slow leaves a breadcrumb in slow-requests.log (the live app's
# INFO logs for app.webapp.* are dropped, that file persists).
_SLOW_SCAN_S = 1.0

_GitStatusCache = Dict[Tuple[str, Tuple[str, ...]], Tuple[float, Dict[str, Any]]]


def _timed_git_status(project_dir: Path, app_dirs: Tuple[str, ...]) -> Tuple[Dict[str, Any], float]:
    started = time.perf_counter()
    status = git_status(project_dir)
    row = status.to_dict()
    if status.is_git:
        # Local refs only: the fetch that refreshes them runs apart from this poll.
        row["upstream"] = git_upstream.upstream_state(project_dir, status.default_branch).to_dict()
        row["restart_needed"] = git_upstream.was_pulled(project_dir) and _runs_an_app(project_dir, app_dirs)
    return row, time.perf_counter() - started


_OWN_CHECKOUT = Path(__file__).resolve().parents[4]


def _registered_app_dirs() -> Tuple[str, ...]:
    """The folders of every registered app's bat, plus this launcher's own checkout."""
    dirs = [str(Path(a.bat_path).resolve().parent).lower() for a in load_registry().apps if a.bat_path]
    return tuple(dirs) + (str(_OWN_CHECKOUT).lower(),)


def _runs_an_app(project_dir: Path, app_dirs: Tuple[str, ...]) -> bool:
    """Whether a registered app (or this launcher) is started from inside this repo.

    A pulled repo that starts one runs older code than its checkout until that
    app restarts; a repo with no app has nothing to restart.
    """
    root = str(Path(project_dir).resolve()).lower()
    return any(d == root or d.startswith(root + "\\") or d.startswith(root + "/") for d in app_dirs)


async def _scan_git_status(
    projects_dir: str, ignore: Tuple[str, ...], cache: _GitStatusCache
) -> Dict[str, Any]:
    started_at = time.monotonic()
    projects = scan_project_dirs(Path(projects_dir), list(ignore))
    loop = asyncio.get_running_loop()
    app_dirs = await run_on(SESSION_FILES, _registered_app_dirs)
    timed = await asyncio.gather(
        *(loop.run_in_executor(_GIT_STATUS_POOL, _timed_git_status, p.project_dir, app_dirs) for p in projects)
    )
    payload = {
        "projects": [
            {"id": p.id, **row} for p, (row, _) in zip(projects, timed)
        ]
    }
    # Stamped with the scan's start: it reflects git at or after that moment.
    cache[(projects_dir, ignore)] = (started_at, payload)
    elapsed = time.monotonic() - started_at
    if elapsed >= _SLOW_SCAN_S and projects:
        slowest_s, slowest = max((secs, p.name) for p, (_, secs) in zip(projects, timed))
        slow_logger.info(
            "⏱️ git-status scan: %d repos in %.1fs (git time summed %.1fs, slowest %s %.2fs)",
            len(projects), elapsed, sum(secs for _, secs in timed), slowest, slowest_s,
        )
    return payload


def _git_status_cache(request: Request) -> _GitStatusCache:
    """The app's last scan per key — on app.state so each app instance (each test's) has its own."""
    state = request.app.state
    cache = getattr(state, "git_status_cache", None)
    if cache is None:
        cache = state.git_status_cache = {}
    return cache


def _consume(future: "asyncio.Future[Any]") -> None:
    """Mark a background scan's outcome as retrieved; a failed one keeps the older cache."""
    if not future.cancelled():
        future.exception()


@router.get("/api/claude-code/git-status")
async def claude_git_status(request: Request, fresh: bool = False) -> Dict[str, Any]:
    """Per-project git state for the Coding tiles + Board backlog flags.

    Runs ``git`` once per project (branch + clean/dirty + default
    branch) — fanned out across worker threads. That is ~700 ms of process
    spawns for a fleet of repos, so the last scan is kept in memory: younger
    than :data:`GIT_STATUS_FRESH_S` it is served as is; older, at any age,
    it is served at once while one scan refreshes it behind the response.
    Only a process with no scan yet makes the call wait. Every answer carries
    ``age_seconds``, so the SPA states how old the git state it shows is. A commit or branch switch therefore shows by
    the SPA's one re-read a few seconds after an old answer, or by its
    next ~120 s poll; ``?fresh=true`` (the Projects toolbar's refresh) always waits
    for a scan that starts after the call. A call that waits and overlaps a
    running scan waits for the next one, shared with every call from that
    window; ``shield`` keeps one caller's disconnect from cancelling
    it for the rest.
    """
    global _last_status_demand
    _last_status_demand = time.monotonic()
    cfg: WebappConfig = request.app.state.webapp_config
    key = (str(cfg.projects_dir), tuple(cfg.projects_ignore))
    cache = _git_status_cache(request)
    scan = functools.partial(_scan_git_status, *key, cache)
    cached = None if fresh else cache.get(key)
    if cached is not None:
        age = time.monotonic() - cached[0]
        running = _GIT_STATUS_RUNNING.get(key)
        if age >= GIT_STATUS_FRESH_S and (running is None or running.done()):
            start_or_join(key, _GIT_STATUS_RUNNING, _GIT_STATUS_NEXT, scan).add_done_callback(_consume)
        return {**cached[1], "age_seconds": round(age, 1)}
    future = start_or_join(key, _GIT_STATUS_RUNNING, _GIT_STATUS_NEXT, scan)
    return {**await asyncio.shield(future), "age_seconds": 0.0}


# ------------------------------------------------------------- fetch and sync
# The fetches and fast-forwards get their own threads: each is network-bound
# or writes a checkout, and none may queue behind (or hold up) the status scan.
_SYNC_POOL = TimedExecutor("git-sync", max_workers=8)
# One fetch-all or sync at a time: two overlapping runs would fetch every repo
# twice and could race two fast-forwards on one checkout.
_SYNC_LOCK = asyncio.Lock()
_SYNC_BUSY = "a fetch or Sync all is already running"
# The Sync all run the page is counting along with, and the task that owns it
# (held so the event loop cannot drop a task nobody awaits).
_SYNC_RUN = RunProgress()
_sync_task: "Optional[asyncio.Task[None]]" = None
# The slow fetch cadence, and how recently a page must have asked for git
# status for it to run: nobody looking means no network traffic.
GIT_FETCH_INTERVAL_S = 15 * 60
_FETCH_DEMAND_WINDOW_S = 10 * 60
_last_status_demand = 0.0


def _projects(request: Request) -> List[ProjectDir]:
    cfg: WebappConfig = request.app.state.webapp_config
    return scan_project_dirs(Path(cfg.projects_dir), list(cfg.projects_ignore))


def _git_repos(projects: List[ProjectDir]) -> List[ProjectDir]:
    return [p for p in projects if (p.project_dir / ".git").exists()]


async def _fetch_all(projects: List[ProjectDir]) -> Dict[str, int]:
    loop = asyncio.get_running_loop()
    repos = [p for p in _git_repos(projects) if git_upstream.has_origin(p.project_dir)]
    records = await asyncio.gather(
        *(loop.run_in_executor(_SYNC_POOL, git_upstream.fetch, p.project_dir) for p in repos)
    )
    failed = sum(1 for r in records if not r.ok)
    return {"fetched": len(records) - failed, "failed": failed}


def _sync_one(project: ProjectDir) -> Dict[str, Any]:
    status = git_status(project.project_dir)
    outcome = git_upstream.sync_repo(project.project_dir, status.default_branch)
    return {"id": project.id, "name": project.name, **outcome.to_dict()}


@router.post("/api/claude-code/git-fetch")
async def fetch_all_projects(request: Request) -> Dict[str, Any]:
    """Fetch every project's ``origin`` (the Projects refresh), then drop the status cache.

    The ~120 s poll never fetches; this and the slow cadence below are the only
    network calls, so a fetch failure reads ``unknown`` on the next scan.
    """
    if _SYNC_LOCK.locked():
        raise HTTPException(status_code=409, detail=_SYNC_BUSY)
    async with _SYNC_LOCK:
        counts = await _fetch_all(_projects(request))
    _git_status_cache(request).clear()
    return counts


@router.post("/api/claude-code/pull/{project_id}")
async def pull_project(project_id: str, request: Request) -> Dict[str, Any]:
    """Fast-forward one project, under the same rules as Sync all."""
    project = _project_or_404(request, project_id)
    if _SYNC_LOCK.locked():
        raise HTTPException(status_code=409, detail=_SYNC_BUSY)
    async with _SYNC_LOCK:
        result = await asyncio.get_running_loop().run_in_executor(_SYNC_POOL, _sync_one, project)
    _git_status_cache(request).clear()
    return result


def _sync_one_reported(project: ProjectDir) -> None:
    """One worker's turn: sync a project and record how it ended, never raising."""
    _SYNC_RUN.started(project.name)
    try:
        result = _sync_one(project)
    except Exception as exc:  # noqa: BLE001 -- one project's failure is its line in the report
        slow_logger.warning("❌ sync-all: %s failed: %s", project.name, exc)
        result = {
            "id": project.id, "name": project.name, "outcome": git_upstream.FAILED,
            "reason": f"{type(exc).__name__}: {exc}", "commits": 0, "restored": [], "kept_aside": [],
        }
    _SYNC_RUN.record(result)


async def _run_sync_all(repos: List[ProjectDir], status_cache: Any) -> None:
    """Sync every repo on the pool, then release the lock the request took."""
    error = None
    try:
        loop = asyncio.get_running_loop()
        await asyncio.gather(*(loop.run_in_executor(_SYNC_POOL, _sync_one_reported, p) for p in repos))
    except asyncio.CancelledError:
        # The server is stopping mid-run: say so rather than report a clean finish.
        error = "interrupted"
        raise
    except Exception as exc:  # noqa: BLE001 -- the run must end so the page stops waiting
        slow_logger.exception("❌ sync-all run failed")
        error = f"{type(exc).__name__}: {exc}"
    finally:
        _SYNC_RUN.finish(error)
        status_cache.clear()
        _SYNC_LOCK.release()


@router.post("/api/claude-code/sync-all")
async def sync_all_projects(request: Request) -> Dict[str, Any]:
    """Start Sync all: fetch every repo, fast-forward each clean, on-default, behind-only one.

    Answers at once with the run's progress; ``GET`` follows it. One result per
    git repo: pulled with its commit count, already up to date, or skipped with
    the reason (no remote, fetch failed, dirty, not on the default branch,
    ahead, diverged), or failed with its error. Never stashes, resets, rebases
    or merges; a running app is not restarted, its tile says it needs one.
    """
    global _sync_task
    if _SYNC_LOCK.locked():
        raise HTTPException(status_code=409, detail=_SYNC_BUSY)
    await _SYNC_LOCK.acquire()
    try:
        repos = _git_repos(_projects(request))
        _SYNC_RUN.begin(len(repos))
        _sync_task = asyncio.create_task(_run_sync_all(repos, _git_status_cache(request)))
    except BaseException:
        _SYNC_LOCK.release()
        raise
    return {"run": _SYNC_RUN.snapshot()}


@router.get("/api/claude-code/sync-all")
async def sync_all_progress() -> Dict[str, Any]:
    """The Sync all run in flight, or the last one finished (``null`` before the first)."""
    return {"run": _SYNC_RUN.snapshot()}


async def fetch_tick_forever(app: Any) -> None:
    """Fetch every repo on a slow cadence while a page polls git status.

    Canonical instance only (the caller checks), so a disposable gate webapp
    makes no network calls.
    """
    while True:
        await asyncio.sleep(GIT_FETCH_INTERVAL_S)
        if time.monotonic() - _last_status_demand > _FETCH_DEMAND_WINDOW_S or _SYNC_LOCK.locked():
            continue
        try:
            cfg: WebappConfig = app.state.webapp_config
            projects = scan_project_dirs(Path(cfg.projects_dir), list(cfg.projects_ignore))
            async with _SYNC_LOCK:
                counts = await _fetch_all(projects)
            if counts["failed"]:
                slow_logger.info("⚠️ git fetch cadence: %d fetched, %d failed", counts["fetched"], counts["failed"])
        except Exception:  # noqa: BLE001 -- a failed round must not end the cadence
            logging.getLogger(__name__).exception("❌ git fetch cadence round failed")

"""Package sync: which repos pin a versioned fleet package, and moving them to its latest release.

``GET  /api/package-sync``               -> ``{go_live, packages: [{name, latest, error, repos}], repos: [{id, name, package,
                                            pinned, latest, state, part, settings_error, source_error,
                                            revert_to, pr: {state, number, url, to, why}, live}], prs_read_at, run}``
                                            (``live``, runtime rows only: ``{state, pin, installed, served,
                                            running, why, attempt}``, ``src/package_sync/live.py``)
                                            (``?refresh=1`` reads the package sources again)
``GET  /api/package-sync-progress``      -> the running (or last) run: ``done`` of ``total``, ``current``, ``results``,
                                            ``items`` (the pins it walks: ``{id, name, package, from, to}``)
``POST /api/package-sync/run``           -> starts a run over every listed repo (or ``ids``, or only the
                                            ``pairs`` of ``{id, package}``) to the latest release; a passing
                                            move of a release with a changelog entry merges, majors included
``POST /api/package-sync/retry-skipped`` -> starts a run over only the repo and package pairs the last run
                                            skipped, each once its sessions are idle (a bounded wait); the
                                            last run's other results stay in the report
``POST /api/package-sync/revert/{id}``   -> starts a run moving one repo back to the version it came from
                                            (``?package=``)
``POST /api/package-sync/restart/{id}``  -> installs requirements, then runs that repo's ``tray.bat --restart``,
                                            for a result of the last run that offered it (``?package=``)
``POST /api/package-sync/fix/{id}``       -> files the prompt of a failed or unknown result of the last run as an issue on
                                            that repo (or finds the open one for the same bump) and tells the
                                            chief (``?package=``); ``{repo, number, url, existed, chief}``

The pull requests come from the Board's GitHub cache, never from a search of this route's own.
A visible page sends the Board's view header, which starts that cache's once-per-TTL refresh.

A run goes on on its own thread and survives a closed sheet. One run at a time: a second
start answers 409. The list and the progress are token-gated; starting a run and restarting
an app are passkey-gated, as is filing a fix (``src/middleware/routes.py``), because a run commits, installs,
runs each repo's gate and pushes with this computer's git sign-in.

Merged runtime bumps go live from :func:`go_live_beat`, on the canonical webapp's own tick.

A disposable test instance sets ``LAUNCHER_PACKAGE_SYNC_READ_ONLY=1``: every ``POST`` answers 403.
"""

from __future__ import annotations

import logging
import os
from concurrent.futures import Future
from functools import lru_cache
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

from fastapi import APIRouter, Depends, HTTPException, Request

from app.webapp.route_pools import OUTBOUND, PACKAGE_SYNC, run_on
from app.webapp.routers._helpers import maybe_json
from src.board import view_refresh
from src.build_info import repo_root
from src.chief.events import fix_filed
from src.clients import github as github_client
from src.clients import github_issues
from src.clients import session as session_client
from src.package_sync import READ_ONLY_ENV, failure, golive, journal, live
from src.package_sync.listing import clear_versions, listing, rows
from src.package_sync.move import SKIPPED, Context
from src.package_sync.origin import listed_pin
from src.package_sync.preflight import process_rows
from src.package_sync.repos import PinnedRepo, find
from src.package_sync.restart import RestartError, restart
from src.package_sync.run import Item, run_all
from src.package_sync.turns import with_turn_status
from src.package_sync.waits import until_quiet
from src.progress.run_tracker import RunProgress, idle_snapshot
from src.webapp_config import WebappConfig

logger = logging.getLogger(__name__)


def _refuse_writes_when_read_only(request: Request) -> None:
    """403 every write on this router while ``READ_ONLY_ENV`` is ``1``, one added later included."""
    if request.method != "GET" and os.environ.get(READ_ONLY_ENV) == "1":
        raise HTTPException(status_code=403, detail=f"package sync is read-only here ({READ_ONLY_ENV}=1)")


router = APIRouter(dependencies=[Depends(_refuse_writes_when_read_only)])

_RUN = RunProgress()
# The run in flight, held so it is not collected while its thread works.
_FLIGHT: Set["Future[Any]"] = set()
# Repo ids with a restart in flight, so a second tap does not stack a second one.
_RESTARTING: Set[str] = set()
# (repo id, package) with a filing in flight, so two taps cannot file two issues.
_FILING: Set[Tuple[str, str]] = set()
_BUSY = "an update is already running; wait for it to finish"


def _read(cfg: WebappConfig, refresh: bool) -> Dict[str, Any]:
    pinned = rows(cfg.projects_dir, cfg.projects_ignore)
    body = listing(
        pinned, Path(cfg.projects_dir), github_client.snapshot(), cfg.github_owner,
        github_client.PR_LIMIT, refresh,
    )
    _add_live(body["repos"], [row for row in pinned if row.package.runtime])
    return {**body, "go_live": cfg.package_go_live}


def _add_live(listed: List[Dict[str, Any]], runtime: List[PinnedRepo]) -> None:
    """Each runtime row's installed release, served commit and the last go-live attempt on its pin."""
    if not runtime:
        return
    ports = live.listening_ports()
    processes = lru_cache(maxsize=1)(process_rows)  # one walk for the whole list
    attempts = golive.last_attempts(journal.read())
    rows_by_key = {(row.id, row.package.name): row for row in runtime}
    for item in listed:
        row = rows_by_key.get((item["id"], item["package"]))
        if row is None:
            continue
        pin = listed_pin(row)[0]
        state = live.assess(row, pin, live.app_of(row, ports, processes)).to_dict()
        tried = attempts.get((row.id, row.package.name, pin))
        if tried and state["state"] != live.LIVE:
            state["attempt"] = {"outcome": tried.get("outcome"), "reason": tried.get("reason")}
        item["live"] = state


def _sessions(cfg: WebappConfig) -> Optional[List[Dict[str, Any]]]:
    try:
        live = session_client.list_sessions(cfg.session_host_port)
        return with_turn_status(live, Path(cfg.sessions_state_file))
    except Exception as exc:  # noqa: BLE001 -- an unlisted roster skips the repo, it never passes it
        logger.warning("⚠️ package sync: the live sessions could not be listed (%s)", exc)
        return None


def _snapshot() -> Dict[str, Any]:
    return _RUN.snapshot() or idle_snapshot()


def _running() -> bool:
    snap = _snapshot()
    return bool(snap["started_at"]) and not snap["finished_at"]


def _start(cfg: WebappConfig, items: List[Item], *, carried: Sequence[Dict[str, Any]] = (),
           wait_idle: bool = False) -> Dict[str, Any]:
    """Begin a run over ``items`` on its own thread; 409 while one runs. ``carried``: earlier results it keeps.

    The check and the begin run with no await between them, so two taps cannot both start one.
    The run is handed to its pool here, not from a task, so it starts whatever the event loop does next.
    """
    if _running():
        raise HTTPException(status_code=409, detail=_BUSY)
    if golive.LOCK.locked():
        raise HTTPException(status_code=409, detail="a merged bump is going live; try again in a few minutes")
    # What the run walks, so the page can name the moves still waiting; ``to`` is None for the latest release.
    _RUN.begin(len(items), results=carried, items=[
        {"id": row.id, "name": row.name, "package": row.package.name, "from": row.pinned, "to": target}
        for row, target in items])
    ctx = Context(sessions=lambda: _sessions(cfg), run=str(_snapshot()["started_at"]), own_root=repo_root(),
                  github_owner=cfg.github_owner, quiet=until_quiet)
    names = ", ".join(sorted({row.name for row, _ in items}))
    logger.info("ℹ️ package sync: run %s started over %d repos (%s)", ctx.run, len(items), names)

    def _done(future: "Future[Any]") -> None:
        _FLIGHT.discard(future)
        clear_versions()
        if future.exception() is not None:  # run_all already ended the progress with the error
            logger.error("❌ package sync: run %s stopped (%s)", ctx.run, future.exception())

    future = PACKAGE_SYNC.submit(run_all, items, ctx, _RUN, Path(cfg.projects_dir), wait_idle=wait_idle)
    _FLIGHT.add(future)
    future.add_done_callback(_done)
    return _snapshot()


def go_live_beat(cfg: WebappConfig) -> None:
    """One sweep of the merged runtime bumps, unless the switch is off or a run is out."""
    if not cfg.package_go_live or os.environ.get(READ_ONLY_ENV) == "1" or not golive.LOCK.acquire(blocking=False):
        return
    try:
        if _running():
            return
        ctx = Context(sessions=lambda: _sessions(cfg), own_root=repo_root())
        golive.sweep(rows(cfg.projects_dir, cfg.projects_ignore), ctx, Path(cfg.projects_dir), cfg)
    finally:
        golive.LOCK.release()


@router.get("/api/package-sync")
async def package_sync_list(request: Request, refresh: bool = False) -> Dict[str, Any]:
    """Every repo that pins a package, with its pin, the latest release and the bot's open PR."""
    cfg: WebappConfig = request.app.state.webapp_config
    if request.headers.get(view_refresh.VIEW_HEADER) == "1":
        view_refresh.on_view(request.app.state, cfg)
    body = await run_on(OUTBOUND, _read, cfg, refresh)
    return {**body, "run": _snapshot()}


@router.get("/api/package-sync-progress")
async def package_sync_progress() -> Dict[str, Any]:
    """How far the running (or last) run is."""
    return _snapshot()


def _named_rows(pinned: List[PinnedRepo], pairs: Any) -> List[PinnedRepo]:
    """The rows the ``pairs`` name, each once; anything else is refused, never widened to more rows."""
    if not isinstance(pairs, list) or not pairs or not all(
            isinstance(p, dict) and isinstance(p.get("id"), str) and isinstance(p.get("package"), str)
            for p in pairs):
        raise HTTPException(status_code=400, detail="pairs must list at least one {id, package}")
    named: List[PinnedRepo] = []
    for repo_id, package in dict.fromkeys((p["id"], p["package"]) for p in pairs):
        row = find(pinned, repo_id, package)
        if row is None:
            raise HTTPException(status_code=404, detail=f"{repo_id} does not pin {package}")
        named.append(row)
    return named


@router.post("/api/package-sync/run")
async def package_sync_run(request: Request) -> Dict[str, Any]:
    """Move every listed repo (or the ``ids`` or ``pairs`` sent) to the latest release, one at a time."""
    cfg: WebappConfig = request.app.state.webapp_config
    body = await maybe_json(request)
    ids = body.get("ids")
    pinned = await run_on(OUTBOUND, rows, cfg.projects_dir, cfg.projects_ignore)
    if "pairs" in body:
        pinned = _named_rows(pinned, body["pairs"])
    elif isinstance(ids, list):
        wanted = {str(i) for i in ids}
        pinned = [r for r in pinned if r.id in wanted]
    if not pinned:
        raise HTTPException(status_code=400, detail="no repo pins a package")
    return _start(cfg, [(row, None) for row in pinned])


@router.post("/api/package-sync/retry-skipped")
async def package_sync_retry_skipped(request: Request) -> Dict[str, Any]:
    """Run again only the repo and package pairs the last run skipped, waiting for their sessions."""
    cfg: WebappConfig = request.app.state.webapp_config
    pinned = await run_on(OUTBOUND, rows, cfg.projects_dir, cfg.projects_ignore)
    if _running():
        raise HTTPException(status_code=409, detail=_BUSY)
    items: List[Item] = []
    carried = []
    for result in _snapshot()["results"]:
        row = find(pinned, result["id"], result["package"]) if result["outcome"] == SKIPPED else None
        if row is None:
            carried.append(result)
        else:
            items.append((row, result["to"] if result["chosen"] else None))
    if not items:
        raise HTTPException(status_code=404, detail="the last run skipped no repo that is still listed")
    return _start(cfg, items, carried=carried, wait_idle=True)


@router.post("/api/package-sync/revert/{project_id}")
async def package_sync_revert(project_id: str, request: Request, package: str = "") -> Dict[str, Any]:
    """Move one repo back to the version its last merged move came from, through the same steps."""
    cfg: WebappConfig = request.app.state.webapp_config
    pinned = await run_on(OUTBOUND, rows, cfg.projects_dir, cfg.projects_ignore)
    row = find(pinned, project_id, package or None)
    if row is None:
        raise HTTPException(status_code=404, detail="that repo pins no package")
    entries = await run_on(OUTBOUND, journal.read)
    target = journal.revert_target(entries, row.id, row.package.name, row.pinned)
    if not target:
        raise HTTPException(status_code=409, detail=f"no merged move to {row.pinned} is on record for {row.name}")
    return _start(cfg, [(row, target)])


@router.post("/api/package-sync/restart/{project_id}")
async def package_sync_restart(project_id: str, request: Request, package: str = "") -> Dict[str, Any]:
    """Restart one app the last run left on the old version, through its own ``tray.bat``."""
    cfg: WebappConfig = request.app.state.webapp_config
    run = _snapshot()
    if _running():
        raise HTTPException(status_code=409, detail="a package sync is running")
    offered = next((r for r in run["results"] if r.get("id") == project_id and r.get("package") == package
                    and r.get("restart") == "tray"), None)
    if offered is None:
        raise HTTPException(status_code=404, detail="the last run offers no restart for that repo")
    pinned = await run_on(OUTBOUND, rows, cfg.projects_dir, cfg.projects_ignore)
    row = find(pinned, project_id, package)
    if row is None:
        raise HTTPException(status_code=404, detail="that repo pins no package")
    if project_id in _RESTARTING:
        raise HTTPException(status_code=409, detail=f"{row.name} is already restarting")
    _RESTARTING.add(project_id)
    try:
        await run_on(PACKAGE_SYNC, restart, row, str(offered["to"]), Context(sessions=lambda: []))
    except RestartError as exc:
        raise HTTPException(status_code=502, detail=str(exc))
    finally:
        _RESTARTING.discard(project_id)
    return {"restarted": project_id}


def _file_fix(cfg: WebappConfig, result: Dict[str, Any]) -> Dict[str, Any]:
    repo, title = str(result["name"]), failure.fix_title(result)
    url = github_issues.open_issue_titled(cfg.github_owner, repo, title)
    existed = url is not None
    if url is None:
        url = github_client.create_issue(cfg.github_owner, repo, title, result["fix_prompt"], ("bug",))
    number = github_client.issue_number_from_url(url)
    # The chief's plan holds one row per issue, so telling it again about an open one is safe.
    chief = fix_filed.FAILED if number is None else fix_filed.publish_fix_filed(
        Path(cfg.chief_inbox_dir), repo, number, url, title, {"repo": None, "issue": None, "pr": None},
        excerpt=f"Filed from a package sync move that did not finish: {title}",
    )
    logger.info("ℹ️ package sync: fix for %s %s at %s (chief %s)", repo,
                "already filed" if existed else "filed", url, chief)
    return {"repo": repo, "number": number, "url": url, "existed": existed, "chief": chief}


@router.post("/api/package-sync/fix/{project_id}")
async def package_sync_fix(project_id: str, request: Request, package: str = "") -> Dict[str, Any]:
    """File one failed or unknown repo's prompt as an issue and hand it to the chief."""
    cfg: WebappConfig = request.app.state.webapp_config
    result = next((r for r in _snapshot()["results"] if r.get("id") == project_id and r.get("package") == package
                   and r.get("fix_prompt")), None)
    if result is None:
        raise HTTPException(status_code=404, detail="the last run has nothing to hand off for that repo")
    key = (project_id, package)
    if key in _FILING:
        raise HTTPException(status_code=409, detail=f"{result['name']} is already being filed")
    _FILING.add(key)
    try:
        return await run_on(OUTBOUND, _file_fix, cfg, result)
    except github_client.GhError as exc:
        logger.warning("⚠️ package sync: the fix for %s was not filed (%s)", result["name"], exc)
        raise HTTPException(status_code=502, detail=f"gh could not file the issue: {exc}")
    finally:
        _FILING.discard(key)

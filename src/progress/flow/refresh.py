"""Fill the work-flow store from GitHub and the lane files.

The lane files are read first (local and instant), then each fleet repo from
its own cursor. A source that fails keeps its earlier rows and is marked
``stale`` or ``unknown``; the others still land. Runs on the hourly tick and on
the page's Refresh, one at a time.
"""

from __future__ import annotations

import logging
import threading
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Dict, Optional

from src.clients import github, github_flow
from src.progress import totals
from src.progress.flow import lanes, store
from src.progress.run_tracker import RunProgress

logger = logging.getLogger(__name__)

REGISTRY = "github"
# The cursor is this PC's clock and GitHub's differs by seconds; a repeat read is harmless.
OVERLAP = timedelta(minutes=10)

Reader = Callable[[str, str, Optional[datetime]], Dict[str, Any]]

_run_lock = threading.Lock()
_run = RunProgress()


def in_flight() -> bool:
    return _run_lock.locked()


def progress() -> Optional[Dict[str, Any]]:
    """The current or last refresh's progress, None before the first."""
    return _run.snapshot()


def _read_lane_files(conn: Any, chief_file: str, now: str) -> None:
    chief = Path(chief_file) if chief_file else None
    sources = (
        (store.LANE_LOG, lanes.LOG_NAME, lanes.read_log,
         lambda rows: store.save_lanes(conn, store.LANE_LOG, rows, now)),
        (store.CHIEF_MAP, None, lanes.read_chief_map,
         lambda rows: store.save_lanes(conn, store.CHIEF_MAP, rows, now)),
        (store.LANE_EVENTS, lanes.EVENTS_NAME, lanes.read_events,
         lambda rows: store.save_events(conn, rows, now)),
    )
    for source, name, read, save in sources:
        if chief is None:
            store.save_failure(conn, source, "chief_managed_file is not set", now)
            continue
        try:
            save(read(chief.with_name(name) if name else chief))
        except lanes.LaneFileError as exc:
            logger.warning("⚠️ coding flow: %s", exc)
            store.save_failure(conn, source, str(exc), now)


def _read_repo(conn: Any, repo: Dict[str, str], reader: Reader, now: str) -> Optional[int]:
    """One repo's changes since its cursor; returns GitHub's points left."""
    cursor = store.repo_read_at(conn, repo["name"])
    raw = reader(repo["owner"], repo["repo"], store.parse(cursor) - OVERLAP if cursor else None)
    store.save_repo(conn, repo["name"], raw, now)
    return raw.get("remaining")


def _read_github(conn: Any, fleet_config_dir: str, projects_dir: str, reader: Reader, now: str) -> None:
    try:
        repos, skipped = totals.resolve_repos(fleet_config_dir, projects_dir)
    except totals.TotalsError as exc:
        logger.warning("⚠️ coding flow: %s", exc)
        store.save_failure(conn, REGISTRY, str(exc), now)
        _run.begin(0, started_at=now, error=str(exc))
        return
    _run.begin(len(repos) + len(skipped), started_at=now, results=[
        {"repo": s["repo"], "status": totals.SKIPPED_RESULT, "detail": s["reason"]} for s in skipped
    ])
    low_points = False
    failed = 0
    for repo in repos:
        _run.started(repo["name"])
        problem = "GitHub rate limit is low; read again later." if low_points else None
        if problem is None:
            try:
                remaining = _read_repo(conn, repo, reader, now)
                low_points = remaining is not None and remaining < totals.MIN_REMAINING_POINTS
            except (github.GhError, KeyError, TypeError, ValueError) as exc:
                logger.warning("⚠️ coding flow: %s failed: %s", repo["name"], exc)
                problem = f"{type(exc).__name__}: {exc}"
        if problem:
            failed += 1
            store.save_failure(conn, store.GITHUB_PREFIX + repo["name"], problem, now)
        _run.record({"repo": repo["name"], "detail": problem,
                     "status": totals.FAILED_RESULT if problem else totals.OK_RESULT})
    if failed < len(repos):
        with conn:
            store.mark(conn, REGISTRY, now, None)
    logger.info("✅ coding flow: %d repos read, %d failed, %d skipped", len(repos) - failed, failed, len(skipped))


def refresh(
    fleet_config_dir: str, projects_dir: str, chief_file: str, *,
    path: Optional[Path] = None, now: Optional[datetime] = None, reader: Optional[Reader] = None,
) -> bool:
    """Read every source now; False when a refresh is already running. Blocking."""
    if not _run_lock.acquire(blocking=False):
        return False
    started = store.stamp(now or datetime.now(timezone.utc))
    try:
        with closing(store.connect(path or store.db_path())) as conn:
            _read_lane_files(conn, chief_file, started)
            _read_github(conn, fleet_config_dir, projects_dir, reader or github_flow.repo_flow, started)
    finally:
        _run.finish()
        _run_lock.release()
    return True


def start(fleet_config_dir: str, projects_dir: str, chief_file: str) -> bool:
    """:func:`refresh` in a background thread; False when one is already running."""
    if in_flight():
        return False
    threading.Thread(
        target=_refresh_logged, args=(fleet_config_dir, projects_dir, chief_file),
        name="coding-flow-refresh", daemon=True,
    ).start()
    return True


def _refresh_logged(*args: str) -> None:
    try:
        refresh(*args)
    except Exception:  # a thread's exception would otherwise reach stderr only
        logger.exception("❌ coding flow: the refresh stopped")


def due(max_age: timedelta, *, path: Optional[Path] = None, now: Optional[datetime] = None) -> bool:
    """Whether the last try is older than ``max_age`` (or there was none)."""
    tried = [row["tried_at"] for row in store.load(path or store.db_path())["sources"]]
    return not tried or (now or datetime.now(timezone.utc)) - store.parse(max(tried)) >= max_age

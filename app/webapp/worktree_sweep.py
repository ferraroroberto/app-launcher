"""When the worktree sweep runs.

* **A lane ends**: a live session leaves the session-host's list. That pass
  removes the ``finished`` worktrees, and one more follows
  :data:`FOLLOW_UP_SECONDS` later, past fleet-config's grace for a young tree
  and past a process still shutting down.
* **An issue closes**: the Board's GitHub cache shows a closed issue that still
  has its ``<repo>-wt-<N>`` folder. Same two passes.
* **The webapp starts**: one applying pass, for the lanes that ended while it
  was down.
* **Somebody looks**: a viewed Board re-reads a stale list, and its Refresh
  re-reads at once. Those passes only read.

Armed by the canonical checkout's lifespan alone, so a worktree's or the gate's
webapp never scans, let alone removes, a real worktree. The watch reads the
session-host from here, which leaves the session-host process untouched.
"""

from __future__ import annotations

import asyncio
import logging
import threading
import time
from pathlib import Path
from typing import Any, Dict, Optional, Set, Tuple

from app.webapp.route_pools import BOARD_FILES, SESSION_HOST, SWEEP, run_on
from app.webapp.routers.board.board_spawn import read_live_sessions
from src.clients import github as github_client
from src.worktrees.contract import Cards
from src.worktrees.service import Settings, WorktreeSweep

logger = logging.getLogger(__name__)

#: How old the list may get while a Board is open.
VIEW_TTL_SECONDS = 600.0
#: Past the sweep's 10-minute grace for a freshly cut tree.
FOLLOW_UP_SECONDS = 660.0


def settings_from(cfg: Any) -> Settings:
    return Settings(str(cfg.fleet_config_dir), str(cfg.projects_dir), str(cfg.github_owner))


def live_cards(port: int) -> Cards:
    """The live sessions, or ``None`` when the session-host could not say."""
    live, error = read_live_sessions(port)
    return None if error else live


class LaneWatch:
    """Decides, from one reading, whether an applying pass is due."""

    def __init__(self) -> None:
        self._sessions: Optional[Set[str]] = None
        self._closed: Set[Tuple[str, int]] = set()
        self._follow_up: Optional[float] = None

    def observe(
        self, sessions: Optional[Set[str]], closed_with_tree: Set[Tuple[str, int]], now: float,
    ) -> bool:
        """``sessions`` is ``None`` when unread, which ends no lane."""
        first = self._sessions is None and sessions is not None
        ended = bool(sessions is not None and self._sessions and self._sessions - sessions)
        newly_closed = bool(closed_with_tree - self._closed)
        if sessions is not None:
            self._sessions = sessions
        self._closed |= closed_with_tree
        if ended or newly_closed:
            self._follow_up = now + FOLLOW_UP_SECONDS
            return True
        if self._follow_up is not None and now >= self._follow_up:
            self._follow_up = None
            return True
        return first


class SweepRunner:
    """Queues passes on the sweep pool, never more than one waiting."""

    def __init__(self, sweep: Optional[WorktreeSweep] = None) -> None:
        self.sweep = sweep or WorktreeSweep()
        self.armed = False
        self._lock = threading.Lock()
        self._queued: Optional[Tuple[Any, bool]] = None
        self._in_pass = False

    def request(self, cfg: Any, *, apply: bool) -> None:
        if not self.armed:
            return
        with self._lock:
            waiting = self._queued is not None
            self._queued = (cfg, apply or (waiting and self._queued[1]))
            if waiting:
                return
        SWEEP.submit(self._run)

    def on_view(self, cfg: Any) -> None:
        age = self.sweep.age_seconds()
        with self._lock:
            busy = self._in_pass or self._queued is not None
        if not busy and (age is None or age >= VIEW_TTL_SECONDS):
            self.request(cfg, apply=False)

    def _run(self) -> None:
        with self._lock:
            queued, self._queued = self._queued, None
            self._in_pass = True
        try:
            if queued is not None:
                cfg, apply = queued
                self.sweep.run_pass(
                    settings_from(cfg), lambda: live_cards(cfg.session_host_port), apply=apply)
        finally:
            with self._lock:
                self._in_pass = False

    def section(self) -> Dict[str, Any]:
        """The card's list; ``off`` on an instance that never sweeps."""
        return self.sweep.section() if self.armed else {"state": "off"}


RUNNER = SweepRunner()


def _closed_with_tree(projects_dir: str) -> Set[Tuple[str, int]]:
    """Issues the Board cache has as closed whose lane folder is still there."""
    found = set()
    for item in github_client.snapshot().get("done") or []:
        repo, number = item.get("repo"), item.get("number")
        if repo and isinstance(number, int) and (Path(projects_dir) / f"{repo}-wt-{number}").is_dir():
            found.add((repo, number))
    return found


async def tick_forever(app: Any) -> None:
    """The lifespan loop. Waits one tick before its first look."""
    RUNNER.armed = True
    watch = LaneWatch()
    try:
        while True:
            await asyncio.sleep(30.0)  # a literal for the request-budget scan
            try:
                await _look(app, watch)
            except Exception:  # noqa: BLE001 — never take the lifespan down
                logger.exception("❌ worktree sweep watch failed")
    finally:
        RUNNER.armed = False


async def _look(app: Any, watch: LaneWatch) -> None:
    cfg = getattr(app.state, "webapp_config", None)
    if cfg is None:
        return
    cards = await run_on(SESSION_HOST, live_cards, cfg.session_host_port)
    sessions = None if cards is None else {
        str(s.get("session_id")) for s in cards if s.get("alive", True)
    }
    closed = await run_on(BOARD_FILES, _closed_with_tree, cfg.projects_dir)
    if watch.observe(sessions, closed, time.monotonic()):
        RUNNER.request(cfg, apply=True)

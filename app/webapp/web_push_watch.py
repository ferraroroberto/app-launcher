"""The Board events web push watches for while nobody has the app open.

Each beat (:data:`TICK_SECONDS`) does, cheapest first:

* delivers the pushes held through a device's quiet hours, once they are over;
* when a device has Chief questions or Lane merged on, re-reads the chief's
  plan if its file changed: a question nobody has answered yet pushes once
  (keyed by its id, so a restart does not repeat it), and a queue row that
  turns ``merged`` pushes once;
* when a device has Your session needs you on, joins the live sessions the
  way the Board does and pushes once for each card that newly lands in Your
  turn.

With no device subscribed to a kind, its part costs one small file read. The
first beat of a process only records the merged rows and the Your turn cards
it finds, so a restart never replays them. Job failures and red nightlies are
sent where they are detected (:mod:`src.notifications`, :mod:`src.chief.events.ci_failed`).
Armed by the canonical checkout's lifespan alone; :func:`src.web_push.notify`
checks the instance again before any send.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

from app.webapp.route_pools import BOARD_FILES, SESSION_HOST, run_on
from app.webapp.routers.board.board_chief import _reconcile_chief_labels
from app.webapp.routers.board.board_spawn import read_live_sessions
from src import board, web_push
from src.chief.planning import answers as chief_answers
from src.chief.planning.queue_status import QueueStatus

logger = logging.getLogger(__name__)

#: A question or a stopped session reaches the phone within half a minute.
TICK_SECONDS = 30.0


def _question_key(item: Dict[str, Any]) -> str:
    """The chief's own id, else a hash of the question, so a rewrite of the plan
    with the same question does not push again."""
    if item.get("id"):
        return str(item["id"])
    return hashlib.sha256(str(item.get("question") or "").encode("utf-8")).hexdigest()[:12]


def _row_key(row: Dict[str, Any]) -> str:
    return f"{row.get('repo') or ''}{row.get('ref') or ''}"


class Watch:
    """What one beat compares against: the plan file's stamp, the merged rows
    and the Your turn cards of the previous beat."""

    def __init__(self) -> None:
        self._plan_stamp: Optional[Tuple[int, int]] = None
        self._merged: Optional[Set[str]] = None
        self._your_turn: Optional[Set[str]] = None

    def plan_changed(self, plan_file: Path) -> bool:
        try:
            st = plan_file.stat()
            stamp = (st.st_mtime_ns, st.st_size)
        except OSError:
            stamp = (0, 0)
        if stamp == self._plan_stamp:
            return False
        self._plan_stamp = stamp
        return True

    def plan_events(self, plan: Dict[str, Any]) -> List[Tuple[str, str, str, str]]:
        """``(kind, key, title, body)`` for each new question and newly merged row."""
        if plan.get("state") != "ok":
            return []
        events: List[Tuple[str, str, str, str]] = []
        answered = set(plan.get("answered") or [])
        for index, item in enumerate(plan.get("waiting_on_roberto") or []):  # term-name-exempt: the plan format's own field name
            if chief_answers.item_key(item, index) in answered:
                continue
            ref = item.get("ref") or ""
            text = item.get("question") or item.get("text") or ""
            events.append((
                web_push.KIND_CHIEF_QUESTION, _question_key(item),
                "Board: the chief asks", f"{ref}: {text}" if ref else text,
            ))
        merged = {
            _row_key(row): row for row in plan.get("history") or []
            if row.get("status") == QueueStatus.MERGED
        }
        if self._merged is not None:
            for key in sorted(set(merged) - self._merged):
                row = merged[key]
                label = row.get("ref") or ""
                if row.get("repo") and label.startswith("#"):
                    label = f"{row['repo']}{label}"
                events.append((
                    web_push.KIND_LANE_MERGED, key,
                    "Board: a lane merged", f"{label}: {row.get('title') or ''}".strip(": "),
                ))
        self._merged = set(merged)
        return events

    def your_turn_events(self, cards: List[Dict[str, Any]]) -> List[Tuple[str, str, str]]:
        """``(sid, title, body)`` for each card that newly needs the owner."""
        current: Dict[str, Dict[str, Any]] = {}
        for card in cards:
            sid = card.get("session_id") or card.get("state_sid")
            if sid:
                current[f"{sid}:{card.get('status')}"] = card
        first = self._your_turn is None
        fresh = [] if first else sorted(set(current) - (self._your_turn or set()))
        self._your_turn = set(current)
        events = []
        for key in fresh:
            card = current[key]
            sid = str(card.get("session_id") or card.get("state_sid"))
            name = card.get("manual_title") or card.get("shared_name") or card.get("name") or card.get("project") or "session"
            summary = card.get("summary") or {}
            need = summary.get("needs") or summary.get("text") or str(card.get("status") or "").replace("-", " ")
            events.append((sid, "Board: your session needs you", f"{name}: {need}"))
        return events


def _your_turn_cards(cfg: Any) -> Optional[List[Dict[str, Any]]]:
    """The Board's Your turn session cards; ``None`` when the session list is unreadable."""
    live, error = read_live_sessions(cfg.session_host_port)
    if error is not None:
        return None
    state = board.read_sessions_state(Path(cfg.sessions_state_file))
    live = _reconcile_chief_labels(live, state["rows"])
    cards = board.merge_sessions(live, state["rows"])
    return board.build_board(cards, {}, [])["your_turn"]


async def tick_once(cfg: Any, watch: Watch) -> None:
    await run_on(BOARD_FILES, web_push.flush_held)
    plan_kinds = (
        web_push.subscribers_for(web_push.KIND_CHIEF_QUESTION)
        or web_push.subscribers_for(web_push.KIND_LANE_MERGED)
    )
    plan_file = Path(cfg.chief_plan_file)
    if plan_kinds and watch.plan_changed(plan_file):
        plan = await run_on(BOARD_FILES, chief_answers.read_plan_with_answers, plan_file, cfg.github_owner)
        for kind, key, title, body in watch.plan_events(plan):
            await run_on(BOARD_FILES, web_push.notify, kind, key, title, body, "/?board=chief")
    if web_push.subscribers_for(web_push.KIND_NEEDS_YOU):
        cards = await run_on(SESSION_HOST, _your_turn_cards, cfg)
        if cards is not None:
            for sid, title, body in watch.your_turn_events(cards):
                # Each landing in Your turn is its own event: the watch already
                # pushes only on the change, so the key needs only to be new.
                key = f"{sid}:{time.time_ns()}"
                await run_on(
                    BOARD_FILES, web_push.notify, web_push.KIND_NEEDS_YOU, key, title, body,
                    f"/?board={sid}",
                )


async def tick_forever(app: Any) -> None:
    watch = Watch()
    while True:
        cfg = getattr(app.state, "webapp_config", None)
        if cfg is not None:
            try:
                await tick_once(cfg, watch)
            except Exception:  # noqa: BLE001 — one bad beat must not end the watch
                logger.exception("❌ web push watch beat failed")
        await asyncio.sleep(TICK_SECONDS)

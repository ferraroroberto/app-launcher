"""The chief doorbell.

Every :data:`TICK_SECONDS` the canonical webapp checks three facts about the
standing fleet chief and, when all hold, types one fixed, data-free line into
its terminal (:data:`DOORBELL_LINE`):

* the chief is **idle at its prompt**: its Board status, computed through the
  same overlay ``GET /api/board`` uses (:func:`src.board.merge_sessions`), is
  ``idle-finished``, ``awaiting-input`` or ``waiting-on-task``. The last is
  the chief's normal state while lanes run (it ends every turn with a
  background waiter armed): its turn is over and its composer is free, so a
  typed line starts a new turn. ``tool-pending`` (a permission prompt) and
  ``awaiting-decision`` (a picker) are not idle: a typed line would land in
  the dialog, not the composer. A ``working`` label whose terminal has been
  silent for :data:`STALE_WORKING_SECONDS` is also idle: the label is known to
  stick, and the measured output age is the evidence, never
  the label alone;
* its composer is **clean**: the session-host's ``composer_dirty`` is
  ``False``. ``None`` (unknown, or a session-host too old to send it) never
  rings;
* its mailbox holds **pending** events, counted by file name alone per
  fleet-config ``docs/chief-mailbox.md``: root ``*.json`` plus stale claims.
  With Settings > Chief > Autopilot ``on``, a worker event no close-out pass
  has seen yet is not counted (:mod:`src.chief.autopilot`).

The ring is level-triggered. The condition must hold for :data:`DEBOUNCE_SECONDS`
first, so lanes that finish together become one ring. After a ring the bell
waits :data:`BACKOFF_SECONDS`; a chief still idle with pending events after
that never got the ring, so it rings again. The back-off and the claim re-offer
age are the ``chief_rering_seconds`` and ``chief_reoffer_minutes`` settings,
read every tick like the switch. Seeing the chief busy, or the
mailbox empty, means the ring landed, and the back-off ends early.

A ring counts when the session-host confirms its submit, or when the chief then
starts a turn. The host never confirms a line as short as this one: it answers
``unconfirmed`` / ``unverified`` whether or not the line landed, so the ring
watches the chief for up to :data:`LANDING_SECONDS` (:func:`_await_turn`).
Anything else is logged as not delivered with a plain reason
(:mod:`src.chief.lanes.ring_log`), never as rung, and the back-off re-ring covers it.

Off unless ``WebappConfig.chief_doorbell`` is on (default off; the owner turns
it on from Settings > Chief > Doorbell). The config is re-read every
tick, so a Settings save takes effect without a restart. Canonical instance
only, like the coverage tick: a disposable gate webapp must never type into a
real session.

The line carries no count, issue number or worker text. Everything the chief
acts on comes from ``chief_ops.py inbox``.

Breadcrumbs go to ``webapp/chief-doorbell.log``: every ring, and every skip
reason when it changes, repeated every :data:`SKIP_REPEAT_SECONDS` while it
holds (a 3 s tick logging each skip would be ~29k lines a day).
"""

from __future__ import annotations

import asyncio
import functools
import logging
import os
import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Awaitable, Callable, Dict, FrozenSet, List, Optional, Tuple

from app.webapp.route_pools import (
    BOARD_FILES,
    OUTBOUND,
    SESSION_FILES,
    SESSION_HOST,
    run_on,
)
from app.webapp.routers import misc
from app.webapp.routers.board import board_chief
from app.webapp.routers.board.board_spawn import read_live_sessions
from src import board
from src.board.cards import card_status
from src.chief.autopilot import AutopilotCheck
from src.chief.lanes import ring_log
from src.clients import session as session_client
from src.session_view.reading.automatic_turns import (
    DOORBELL_LINE,
    ORIGIN_DOORBELL,
    record_injected,
)
from src.webapp_settings.chief_timings import CHIEF_TIMINGS

logger = logging.getLogger(__name__)

TICK_SECONDS = 3.0
DEBOUNCE_SECONDS = 3.0
#: The re-ring back-off when no setting is stored (``chief_rering_seconds``).
BACKOFF_SECONDS = float(CHIEF_TIMINGS["chief_rering_seconds"].default)

#: A ``working`` chief whose terminal has been silent this long is a stuck
#: label, not a busy chief: a real turn repaints its spinner many times a
#: second, so ten quiet minutes is two orders past any honest pause.
STALE_WORKING_SECONDS = 600.0

#: How long a typed line has to start the chief's turn, and how often to look.
#: The chief's prompt hook normally moves the status within about 3 s.
LANDING_SECONDS = 20.0
LANDING_POLL_SECONDS = 1.0

#: Statuses an idle chief reaches only by starting a turn. ``unknown`` is not one.
TURN_STATUSES = frozenset(
    {card_status.WORKING, card_status.TOOL_PENDING, card_status.AWAITING_DECISION}
)

#: For a chief already labelled ``working`` (a stuck label), output this long after
#: the send is its turn running: the typed line's own echo is over within a second.
TURN_OUTPUT_SECONDS = 5.0

#: An unchanged skip reason is logged again this often, so a long hold shows
#: in ``chief-doorbell.log`` instead of vanishing after its first line.
SKIP_REPEAT_SECONDS = 600.0

#: A ``.claimed/`` claim older than this counts as pending again, when no
#: ``chief_reoffer_minutes`` is stored (``chief_ops.CLAIM_STALE_SECONDS``).
CLAIM_STALE_MS = CHIEF_TIMINGS["chief_reoffer_minutes"].default * 60_000

_CLAIM_NAME = re.compile(r"^(\d+)-(.+)\.json$")

#: Board statuses that mean "at its prompt, nothing pending on screen".
#: ``waiting-on-task`` is included because the chief ends every turn with a
#: background waiter armed: its turn is over and its composer is free, and a
#: typed line starts a new turn while the waiter keeps running.
IDLE_STATUSES = card_status.DOORBELL_IDLE


def doorbell_on(cfg: object) -> bool:
    """Only a real ``True`` arms it: it types into a live session, so a
    config without the key (a stub) or a non-boolean reads as off."""
    return getattr(cfg, "chief_doorbell", False) is True


def rering_seconds(cfg: object) -> float:
    """The back-off after a ring; a config without the key uses today's value."""
    return float(getattr(cfg, "chief_rering_seconds", BACKOFF_SECONDS))


def claim_stale_ms(cfg: object) -> int:
    """The claim re-offer age in ms; a config without the key uses today's value."""
    return int(getattr(cfg, "chief_reoffer_minutes", CLAIM_STALE_MS // 60_000)) * 60_000


def is_counted_name(entry: Any) -> bool:
    return (
        entry.name.endswith(".json")
        and not entry.name.startswith(".")
        and entry.is_file()
    )


#: Given the root's event names, those the bells leave to the autopilot pass
#: for now (:meth:`src.chief.autopilot.AutopilotCheck.held_events`).
Hold = Callable[[List[str]], FrozenSet[str]]


def root_names(inbox_dir: Path, hold: Optional[Hold] = None) -> List[str]:
    """The root's counted event names, less those ``hold`` keeps back. Raises
    ``OSError`` (``FileNotFoundError`` for a missing mailbox) as ``scandir`` does."""
    with os.scandir(inbox_dir) as entries:
        names = [e.name for e in entries if is_counted_name(e)]
    if hold is None or not names:
        return names
    held = hold(names)
    return [name for name in names if name not in held]


def count_pending(
    inbox_dir: Path, now_ms: int, stale_ms: int = CLAIM_STALE_MS, hold: Optional[Hold] = None
) -> Optional[int]:
    """Pending events in ``inbox_dir`` by the mailbox contract's counting rule.

    ``R + S``: regular, non-dot ``*.json`` files in the root, plus those in
    ``.claimed/`` whose claim is stale (or carries no readable time). Opens no
    file unless ``hold`` (the autopilot, when on) reads a root event's kind; the
    root events it holds are not counted. A missing directory is ``0``; one
    present but not listable is ``None`` (unknown), never ``0``.
    """
    try:
        root = len(root_names(inbox_dir, hold))
    except FileNotFoundError:
        return 0
    except OSError:
        return None
    claimed_dir = inbox_dir / ".claimed"
    try:
        with os.scandir(claimed_dir) as entries:
            names = [e.name for e in entries if is_counted_name(e)]
    except FileNotFoundError:
        return root
    except OSError:
        return None
    stale = 0
    for name in names:
        match = _CLAIM_NAME.match(name)
        if match is None or now_ms - int(match.group(1)) >= stale_ms:
            stale += 1
    return root + stale


@dataclass(frozen=True)
class Observation:
    """One tick's facts. ``None`` in a field means it could not be read."""

    pending: Optional[int]
    chief_sid: Optional[str] = None
    status: Optional[str] = None
    dirty: Optional[bool] = None
    #: Seconds since the chief's terminal last produced output; ``None`` when
    #: the session-host sent no usable stamp.
    output_age: Optional[float] = None
    #: Set when a fact could not be established (host unreadable, no chief).
    blocked: Optional[str] = None

    @property
    def idle(self) -> Optional[bool]:
        if self.status is None:
            return None
        if self.status == "working" and self.output_age is not None:
            return self.output_age >= STALE_WORKING_SECONDS
        return self.status in IDLE_STATUSES

    def summary(self) -> str:
        age = "-" if self.output_age is None else f"{self.output_age:.0f}s"
        return (
            f"idle={self.idle} status={self.status} dirty={self.dirty} "
            f"output_age={age} pending={self.pending} chief={(self.chief_sid or '-')[:8]}"
        )


def _output_age(stamp: Any, now_epoch: float) -> Optional[float]:
    """Seconds since the host's ``last_output_at`` epoch stamp, or ``None``
    when it is absent or not a positive number (an older host, ``0`` for
    "never recorded"). A stamp ahead of the clock reads as age ``0``."""
    if isinstance(stamp, bool) or not isinstance(stamp, (int, float)) or stamp <= 0:
        return None
    return max(0.0, now_epoch - float(stamp))


def autopilot_hold(cfg: Any, autopilot: Optional[AutopilotCheck], now_ms: int) -> Optional[Hold]:
    """The root events ``autopilot`` keeps from the bells this tick, as a
    :data:`Hold`; ``None`` when there is no autopilot to ask."""
    if autopilot is None:
        return None
    return lambda names: autopilot.held_events(cfg, names, now_ms)


async def observe(cfg: Any, autopilot: Optional[AutopilotCheck] = None) -> Observation:
    """Read the chief's facts, the file and session reads off the loop.

    The pending count runs first and an empty mailbox stops there, so the
    steady state costs two directory listings and no session reads. With the
    autopilot on, a worker event no pass has seen yet is not counted. The label
    reconcile stays on the loop, as in ``GET /api/board``: it schedules the
    chief-pointer write with ``create_task``.
    """
    now_ms = int(time.time() * 1000)
    pending = await run_on(
        BOARD_FILES, count_pending, Path(cfg.chief_inbox_dir), now_ms,
        claim_stale_ms(cfg), autopilot_hold(cfg, autopilot, now_ms),
    )
    if not pending:
        return Observation(pending=pending)
    obs, _cards = await read_chief(cfg, pending)
    return obs


async def read_chief(
    cfg: Any, pending: Optional[int]
) -> Tuple[Observation, List[Dict[str, Any]]]:
    """The chief's facts beside ``pending``, plus every Board card they were
    read from (the fallback wake counts busy worker slots over them). A host
    that cannot be read, or no live chief, is ``blocked`` with no cards."""
    (live, host_error), state = await asyncio.gather(
        run_on(SESSION_HOST, read_live_sessions, cfg.session_host_port),
        run_on(BOARD_FILES, board.read_sessions_state, Path(cfg.sessions_state_file)),
    )
    if host_error is not None:
        return Observation(pending=pending, blocked=f"session-host unreadable: {host_error}"), []
    live = board_chief._reconcile_chief_labels(live, state["rows"])
    chief = board_chief._find_chief(live)
    if not chief:
        return Observation(pending=pending, blocked="no live chief"), []
    sid = str(chief.get("session_id") or "")
    # A session-host that predates the composer field sends none: unknown.
    dirty = chief.get("composer_dirty")
    if not isinstance(dirty, bool):
        dirty = None
    status = None
    cards = await run_on(BOARD_FILES, board.merge_sessions, live, state["rows"])
    for card in cards:
        if str(card.get("session_id") or "") == sid:
            status = str(card.get("status") or "") or None
            break
    return Observation(
        pending=pending,
        chief_sid=sid,
        status=status,
        dirty=dirty,
        output_age=_output_age(chief.get("last_output_at"), time.time()),
    ), cards


class Doorbell:
    """The debounce + back-off state machine. Pure: time comes in as an
    argument, so tests drive it without sleeping."""

    def __init__(self) -> None:
        self._eligible_since: Optional[float] = None
        self._last_ring: Optional[float] = None

    def decide(self, obs: Observation, now: float, backoff: float = BACKOFF_SECONDS) -> str:
        """``"ring"``, or the reason not to. ``backoff`` is the re-ring wait."""
        if obs.blocked:
            self._eligible_since = None
            return obs.blocked
        if obs.pending is None:
            self._eligible_since = None
            return "pending unknown"
        if obs.pending <= 0:
            # The chief drained its mailbox: the last ring (if any) landed.
            self._eligible_since = None
            self._last_ring = None
            return "mailbox empty"
        if obs.idle is not True:
            self._eligible_since = None
            if obs.idle is False:
                # Busy: the chief took the ring, or is working anyway. A
                # later idle with pending events is a new condition.
                self._last_ring = None
                return f"chief not idle ({obs.status})"
            return "chief status unknown"
        if obs.dirty is not False:
            self._eligible_since = None
            return "composer dirty" if obs.dirty else "composer unknown"
        if self._last_ring is not None and now - self._last_ring < backoff:
            return "backing off after ring"
        if self._eligible_since is None:
            self._eligible_since = now
        if now - self._eligible_since < DEBOUNCE_SECONDS:
            return "debouncing"
        self._eligible_since = None
        self._last_ring = now
        return "ring"


class SkipLog:
    """Log a skip reason when it changes, and again every
    :data:`SKIP_REPEAT_SECONDS` while it holds."""

    def __init__(self, what: str = "doorbell", log: logging.Logger = logger) -> None:
        self._last: Optional[str] = None
        self._logged_at: float = 0.0
        self._what = what
        self._log = log

    def note(self, reason: str, obs: Optional[Observation], now: float) -> None:
        if reason == self._last and now - self._logged_at < SKIP_REPEAT_SECONDS:
            return
        self._last = reason
        self._logged_at = now
        detail = f" ({obs.summary()})" if obs is not None else ""
        self._log.info("🔕 chief %s skip: %s%s", self._what, reason, detail)

    def reset(self) -> None:
        self._last = None


async def tick_once(
    cfg: Any,
    bell: Doorbell,
    skips: SkipLog,
    *,
    now: Callable[[], float] = time.monotonic,
    observe_fn: Callable[[Any], Awaitable[Observation]] = observe,
    send_fn: Callable[..., Dict[str, Any]] = session_client.send_input,
    record_fn: Callable[..., bool] = record_injected,
) -> str:
    """One tick. Returns the decision (``"ring"``, a skip reason, or ``"off"``)."""
    tick_now = now()
    if cfg is None or not doorbell_on(cfg):
        skips.note("off", None, tick_now)
        return "off"
    try:
        obs = await observe_fn(cfg)
    except Exception as exc:  # noqa: BLE001 — a failed read is a skip, never a crash
        reason = f"observe failed: {exc}"
        skips.note(reason, None, tick_now)
        return reason
    decision = bell.decide(obs, tick_now, rering_seconds(cfg))
    if decision != "ring":
        skips.note(decision, obs, tick_now)
        return decision
    skips.reset()
    # The back-off already started: a host that refuses the write is retried
    # after the back-off, not hammered every tick.
    return await ring(cfg, obs, "doorbell", send_fn=send_fn, record_fn=record_fn)


def ring_verdict(body: Dict[str, Any]) -> str:
    """The host's own word: ``"ring"`` only for a delivered, confirmed submit; anything
    it did not confirm (deferred, unconfirmed, a field missing) is ``"ring not delivered"``."""
    if body.get("delivered") is True and body.get("submit_state") == "confirmed":
        return "ring"
    return "ring not delivered"


def _chief_took_line(before: Observation, after: Observation, elapsed: float) -> bool:
    """Whether ``after``, read ``elapsed`` seconds past the send, shows the chief took the line."""
    if after.chief_sid != before.chief_sid or after.status not in TURN_STATUSES:
        return False
    if before.status not in TURN_STATUSES:
        return True
    return after.output_age is not None and elapsed - after.output_age >= TURN_OUTPUT_SECONDS


async def _await_turn(cfg: Any, before: Observation) -> Optional[str]:
    """``None`` once the chief started a turn after a typed line, else why that was not seen."""
    sent = time.monotonic()
    seen = False
    # request-budget-exempt: a bounded wait (at most LANDING_SECONDS) inside one ring, never a background loop.
    while time.monotonic() - sent < LANDING_SECONDS:
        await asyncio.sleep(LANDING_POLL_SECONDS)
        try:
            after, _cards = await read_chief(cfg, before.pending)
        except Exception as exc:  # noqa: BLE001 — an unread chief is not a verdict
            logger.debug("chief ring: chief unreadable after the send (%r)", exc)
            continue
        seen = seen or after.status is not None
        if _chief_took_line(before, after, time.monotonic() - sent):
            return None
    return ring_log.NO_TURN if seen else ring_log.UNREADABLE


async def _host_build(cfg: Any) -> Tuple[str, str]:
    """The session-host's ``(sha, freshness against this webapp)`` for a lost ring's line."""
    try:
        facts = await run_on(OUTBOUND, misc.session_host_against_webapp, cfg.session_host_port)
    except Exception as exc:  # noqa: BLE001 — the lost ring is still logged
        logger.debug("chief ring: session-host build unreadable (%r)", exc)
        return "unknown", "unknown"
    return facts["git_sha"] or "unknown", facts["freshness"]


async def ring(
    cfg: Any,
    obs: Observation,
    why: str,
    *,
    send_fn: Callable[..., Dict[str, Any]] = session_client.send_input,
    record_fn: Callable[..., bool] = record_injected,
    log: logging.Logger = logger,
) -> str:
    """Type :data:`DOORBELL_LINE` into the chief and record it: ``"ring"`` once the
    line is proven to have landed, ``"ring not delivered"`` when it is not, or
    ``"ring failed"`` when the session-host refuses the write. ``why`` names the
    bell in the log line."""
    # Taken before the send: the transcript line can land before send_input
    # returns, and the ledger row must not be later than the line it matches.
    sent_at = time.time()
    try:
        result = await run_on(
            SESSION_HOST, send_fn, cfg.session_host_port, obs.chief_sid, DOORBELL_LINE, True
        )
    except session_client.SessionHostError as exc:
        sha, freshness = await _host_build(cfg)
        log.warning(
            "⚠️ chief %s ring failed: %s status=%s %s (%s) host=%s/%s why=[%s]",
            why, type(exc).__name__, exc.status, exc, obs.summary(),
            sha, freshness, ring_log.refused_why(exc.status, freshness),
        )
        return "ring failed"
    # The Chat pane folds this turn from the row; a failed write is logged by
    # the ledger and only leaves the turn to the fixed-line match.
    await run_on(
        SESSION_FILES, record_fn, obs.chief_sid, DOORBELL_LINE, ORIGIN_DOORBELL, now=sent_at
    )
    body = result if isinstance(result, dict) else {}
    verdict, proof, lost = ring_verdict(body), "submit confirmed", None
    if verdict != "ring" and body.get("delivered") is True and body.get("submit_state") == "unconfirmed":
        lost = await _await_turn(cfg, obs)
        if lost is None:
            verdict, proof = "ring", "chief started a turn"
    after = int(time.time() - sent_at)
    if verdict == "ring":
        log.info(
            "🔔 chief %s rang, %s after=%ds (%s) reason=%s",
            why, proof, after, obs.summary(), body.get("reason"),
        )
        return verdict
    sha, freshness = await _host_build(cfg)
    log.warning(
        "⚠️ chief %s ring not delivered: submit_state=%s delivered=%s reason=%s "
        "after=%ds (%s) host=%s/%s why=[%s]",
        why, body.get("submit_state"), body.get("delivered"), body.get("reason"), after,
        obs.summary(), sha, freshness, lost or ring_log.undelivered_why(body, freshness),
    )
    return verdict


async def tick_forever(app: Any, autopilot: Optional[AutopilotCheck] = None) -> None:
    """The lifespan loop. Reads ``app.state.webapp_config`` every tick.
    ``autopilot`` is the chief tick's, so the bell sees what its passes saw."""
    bell = Doorbell()
    skips = SkipLog()
    observe_fn = functools.partial(observe, autopilot=autopilot)
    while True:
        try:
            await tick_once(getattr(app.state, "webapp_config", None), bell, skips,
                            observe_fn=observe_fn)
        except Exception:  # noqa: BLE001 — never take the lifespan down
            logger.exception("❌ chief doorbell tick failed")
        await asyncio.sleep(TICK_SECONDS)

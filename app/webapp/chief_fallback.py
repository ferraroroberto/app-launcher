"""The chief's fallback wake.

The doorbell (:mod:`app.webapp.chief_doorbell`) rings the chief within
seconds of new mail, but it holds off whenever a fact is unknown, and it can
be switched off. Nothing else wakes the chief until the owner types. This
check is the backstop: every :data:`TICK_SECONDS` it asks whether the chief
has been left waiting for ``WebappConfig.chief_fallback_minutes`` (N), and if
so it rings once with the doorbell's own line. It rings when either holds:

* a **mailbox event has waited** longer than N minutes, judged by the publish
  time in its file name (a stale claim by its claim time), per fleet-config
  ``docs/chief-mailbox.md``;
* **a chief-managed lane is parked at a turn end**: the lane's session is idle
  (Board status ``idle-finished``) and its last published turn end, the mtime
  of the hook's ``.turn-end-<sid>`` mark, is N minutes old. The doorbell rings
  on events, so a lane the chief steered into waiting on something that changes
  with no event (a forge's merge status settling) would sit there forever. A
  lane rings once per park: it re-arms when it publishes a newer turn end or
  leaves the idle list. A lane with no mark has no turn end to age and never
  rings;
* **worker slots are free and a queued plan row could start**: the free count
  is the worker cap minus the live worker sessions, counted as the chief's own
  rails count them (alive, not external, not the chief, not a Telegram channel
  session, and under the ``chief`` cap scope only the sessions in the
  chief-managed registry). A cap of 0 never has a free slot. Whether a row
  could start is the chief drain's rule (:mod:`src.chief.lanes.startable`): no ring
  when every row is held or an open ``slots-idle`` ask covers the slot, and a
  ring when that cannot be established.

It keeps the doorbell's safety: never while the chief is mid-turn, at a
picker or with a half-typed message in its composer. One exception: a
composer that reads as *unknown* for N minutes no longer holds the ring,
since an unknown composer would otherwise hold it forever. It never rings
more than once per N minutes, and N = 0 turns it off.

It runs whether or not the doorbell switch is on, because it is the only
wake left when the doorbell is off. Canonical instance only, like the
doorbell. Rings and skip reasons go to ``webapp/chief-doorbell.log`` through
a child of the doorbell's logger.

The same loop fires the chief's due plan reminders (:mod:`src.chief.planning.reminders`)
off the pass's one plan read. That step runs even when N = 0, since turning the
ring off is no reason to drop a follow-up; the event it publishes is rung for
like any other mail.

Last, it runs fleet-config's close-out pass (:mod:`src.chief.autopilot`) behind
``WebappConfig.chief_autopilot``, handed the free slots this pass read so it
reads no sessions of its own. Its summary, and any pass that ends unknown, go
to the same log. With the switch ``on`` the ring waits for that pass: a worker
event no pass has seen does not count as waiting, and free slots ring only when
a pass has already run with the same reading and left them idle.
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Awaitable, Callable, Dict, Iterable, List, Optional, Set, Tuple

from app.webapp import chief_doorbell
from app.webapp.chief_doorbell import Observation
from app.webapp.route_pools import BOARD_FILES, OUTBOUND, run_on
from src._json_io import read_json_or
from src.board.cards import card_status
from src.chief.autopilot import AutopilotCheck, SlotReading
from src.chief.lanes.startable import StartableCheck, admission_settings
from src.chief.planning.plan import read_plan_index
from src.chief.planning.queue_status import QueueStatus, queue_status
from src.chief.planning.reminders import ReminderCheck

logger = logging.getLogger(f"{chief_doorbell.__name__}.fallback")

#: How often the check looks. The smallest N is one minute, so a 30 s beat
#: rings at most half a minute late and costs two directory listings and one
#: plan read while nothing waits.
TICK_SECONDS = 30.0

_EVENT_NAME = re.compile(r"^(\d+)-(.+)\.json$")
_CHANNEL_LABEL_PREFIX = "telegram:"
_SCOPE_CHIEF = "chief"
#: The turn-end hook's per-session debounce mark, written only when it publishes a
#: turn end, so its mtime is that session's last published one.
_TURN_END_MARK = ".turn-end-{sid}"


def fallback_minutes(cfg: Any) -> int:
    """N from the config; anything but a non-negative int reads as off."""
    value = getattr(cfg, "chief_fallback_minutes", 0)
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return 0
    return value


def _stamped_ages(names: Iterable[str], now_ms: int) -> List[float]:
    ages = []
    for name in names:
        match = _EVENT_NAME.match(name)
        if match is not None:
            ages.append(max(0.0, (now_ms - int(match.group(1))) / 1000.0))
    return ages


def oldest_pending_age(
    inbox_dir: Path, now_ms: int, stale_ms: int = chief_doorbell.CLAIM_STALE_MS,
    hold: Optional[chief_doorbell.Hold] = None,
) -> Optional[float]:
    """Seconds the oldest pending event has waited, or ``None`` when none is
    pending. Pending is the doorbell's rule: root events plus stale claims,
    less the root events ``hold`` keeps for the autopilot. A file name without
    a time stamp carries no age and is skipped. Raises ``OSError`` when the
    mailbox exists but cannot be listed."""
    try:
        root = chief_doorbell.root_names(inbox_dir, hold)
    except FileNotFoundError:
        return None
    try:
        claimed = chief_doorbell.root_names(inbox_dir / ".claimed")
    except FileNotFoundError:
        claimed = []
    stale_s = stale_ms / 1000.0
    ages = _stamped_ages(root, now_ms)
    ages += [age for age in _stamped_ages(claimed, now_ms) if age >= stale_s]
    return max(ages) if ages else None


def queued_rows(plan_file: Path, index: Optional[Dict[str, Any]] = None) -> Optional[int]:
    """Plan queue rows whose status is ``queued``; ``None`` when the plan
    cannot be read. No plan file is a known zero. ``index`` is the plan as the
    pass already read it."""
    index = index or read_plan_index(plan_file)
    if index["state"] != "ok":
        return None
    return sum(1 for row in index["queue"] if queue_status(row) is QueueStatus.QUEUED)


def managed_sids(managed_file: Path) -> Optional[Set[str]]:
    """Session ids the chief recorded at dispatch; ``None`` when the registry
    is present but unreadable. A missing registry is an empty set."""
    if not managed_file.exists():
        return set()
    rows = read_json_or(managed_file, None, "chief-managed registry", expect=dict)
    return None if rows is None else set(rows)


def busy_workers(
    cards: List[Dict[str, Any]], chief_sid: Optional[str], managed: Optional[Set[str]]
) -> int:
    """Live worker sessions, counted as fleet-config's ``alive_worker_count``
    counts them. ``managed`` of ``None`` counts every session (``all`` scope)."""
    return sum(
        1
        for c in cards
        if c.get("alive") is True
        and c.get("kind") != "external"
        and not str(c.get("label") or "").startswith(_CHANNEL_LABEL_PREFIX)
        and c.get("label") != "chief"
        and str(c.get("session_id") or "") != (chief_sid or "")
        and (managed is None or str(c.get("session_id") or "") in managed)
    )


@dataclass(frozen=True)
class IdleLane:
    """A chief-managed lane idle at a turn end: its id and when that turn end was published."""

    sid: str
    ended_at: float


def lane_turn_ends(cfg: Any, period: float, now: float) -> Optional[Tuple[IdleLane, ...]]:
    """Chief-managed sessions whose last published turn end is at least ``period``
    seconds old, read from the hook's marks alone so a pass with no such lane reads
    no sessions. ``None`` when the registry is present but unreadable. A session
    with no mark is left out: with no turn end there is no age to judge."""
    managed = managed_sids(Path(cfg.chief_managed_file))
    if managed is None:
        return None
    inbox = Path(cfg.chief_inbox_dir)
    lanes = []
    for sid in sorted(managed):
        try:
            ended_at = (inbox / _TURN_END_MARK.format(sid=sid)).stat().st_mtime
        except OSError:
            continue
        if now - ended_at >= period:
            lanes.append(IdleLane(sid, ended_at))
    return tuple(lanes)


def idle_lanes(
    turn_ends: Tuple[IdleLane, ...], cards: List[Dict[str, Any]], chief_sid: Optional[str]
) -> Tuple[IdleLane, ...]:
    """The ``turn_ends`` whose session is alive, is not the chief and still reads
    ``idle-finished`` on the Board: one that is working again is not parked."""
    idle = {
        str(c.get("session_id") or "")
        for c in cards
        if c.get("alive") is True and c.get("status") == card_status.IDLE_FINISHED
    }
    return tuple(lane for lane in turn_ends if lane.sid in idle and lane.sid != (chief_sid or ""))


@dataclass(frozen=True)
class Facts:
    """One check's facts. ``None`` in a count means it could not be read."""

    #: Seconds the oldest pending event has waited; ``None`` when none is pending.
    oldest_age: Optional[float]
    queued: Optional[int]
    free_slots: Optional[int] = None
    #: The chief, read only when a reason to ring exists.
    chief: Optional[Observation] = None
    #: ``False`` when no queued row can start; ``None`` unknown or not asked.
    startable: Optional[bool] = None
    #: The free slots wait for an autopilot pass to drain them before they ring.
    slots_held: bool = False
    #: Chief-managed lanes parked at a turn end for the window; empty when none or not read.
    idle_lanes: Tuple[IdleLane, ...] = ()


def free_slots(cfg: Any, cards: List[Dict[str, Any]], chief_sid: Optional[str]) -> Optional[int]:
    """The worker cap minus the busy workers; ``None`` when the chief-managed
    registry the ``chief`` scope counts by cannot be read."""
    managed: Optional[Set[str]] = None
    if str(getattr(cfg, "chief_worker_cap_scope", _SCOPE_CHIEF)) == _SCOPE_CHIEF:
        managed = managed_sids(Path(cfg.chief_managed_file))
        if managed is None:
            return None
    return max(0, int(cfg.chief_worker_cap) - busy_workers(cards, chief_sid, managed))


async def observe(cfg: Any, plan: Optional[Dict[str, Any]] = None,
                  startable: Optional[StartableCheck] = None,
                  autopilot: Optional[AutopilotCheck] = None) -> Facts:
    """Read the mailbox and the plan, and the chief only when one of them
    gives a reason to ring, so the steady state reads no sessions. Whether a
    queued row can start is asked only when free slots are the sole reason and
    the chief could be rung. ``autopilot`` keeps back what its pass has yet to
    see: worker events, and free slots it has not drained."""
    now_ms = int(time.time() * 1000)
    period = fallback_minutes(cfg) * 60
    oldest, queued, turn_ends = await asyncio.gather(
        run_on(BOARD_FILES, oldest_pending_age, Path(cfg.chief_inbox_dir), now_ms,
               chief_doorbell.claim_stale_ms(cfg),
               chief_doorbell.autopilot_hold(cfg, autopilot, now_ms)),
        run_on(BOARD_FILES, queued_rows, Path(cfg.chief_plan_file), plan),
        run_on(BOARD_FILES, lane_turn_ends, cfg, period, now_ms / 1000.0),
    )
    if not ((oldest is not None and oldest >= period) or queued or turn_ends):
        return Facts(oldest_age=oldest, queued=queued)
    obs, cards = await chief_doorbell.read_chief(cfg, None)
    parked = idle_lanes(turn_ends or (), cards, obs.chief_sid)
    slots = None
    can_start = None
    if obs.blocked is None:
        slots = await run_on(BOARD_FILES, free_slots, cfg, cards, obs.chief_sid)
        mail_waited = oldest is not None and oldest >= period
        if slots and queued and not mail_waited and obs.idle is True and obs.dirty is not True:
            check = startable or StartableCheck()
            can_start = await run_on(OUTBOUND, check.check, str(cfg.fleet_config_dir),
                                     str(cfg.chief_plan_file), obs.chief_sid, cards,
                                     admission_settings(cfg))
    held = autopilot is not None and autopilot.holds_slot_ring(cfg, (slots, queued, can_start))
    return Facts(oldest_age=oldest, queued=queued, free_slots=slots, chief=obs,
                 startable=can_start, slots_held=held, idle_lanes=parked)


def slot_reading(facts: Optional[Facts]) -> SlotReading:
    """The free slots, queued rows and startable answer this pass read, for the
    autopilot step; ``None`` when the pass read no slots."""
    if facts is None or facts.free_slots is None or facts.queued is None:
        return None
    return facts.free_slots, facts.queued, facts.startable


def _reason(facts: Facts, period: float, parked: List[IdleLane], now_epoch: float) -> Optional[str]:
    if facts.oldest_age is not None and facts.oldest_age >= period:
        return f"mailbox event waited {facts.oldest_age / 60:.0f} min"
    if parked:
        longest = max(now_epoch - lane.ended_at for lane in parked)
        return f"{len(parked)} lane(s) idle at a turn end, longest {longest / 60:.0f} min"
    if facts.free_slots and facts.queued and facts.startable is not False and not facts.slots_held:
        return f"{facts.free_slots} free slot(s) while {facts.queued} plan row(s) queued"
    return None


class Fallback:
    """The once-per-N-minutes state machine. Pure: time comes in as an
    argument, so tests drive it with a fake clock."""

    def __init__(self) -> None:
        self._last_ring: Optional[float] = None
        self._unknown_since: Optional[float] = None
        #: Lane id -> the turn end already rung for: one ring per park.
        self._lanes_rung: Dict[str, float] = {}

    def _parked(self, facts: Facts) -> List[IdleLane]:
        """The idle lanes not yet rung for. A lane that left the idle list or
        published a newer turn end re-arms."""
        self._lanes_rung = {
            lane.sid: self._lanes_rung[lane.sid]
            for lane in facts.idle_lanes
            if self._lanes_rung.get(lane.sid) == lane.ended_at
        }
        return [lane for lane in facts.idle_lanes if lane.sid not in self._lanes_rung]

    def decide(
        self, facts: Facts, minutes: int, now: float, now_epoch: Optional[float] = None
    ) -> Tuple[str, Optional[str]]:
        """``("ring", reason)``, or a skip reason and ``None``. ``now_epoch`` is
        the wall clock the lanes' turn-end times are read against."""
        if minutes <= 0:
            self._last_ring = None
            self._unknown_since = None
            self._lanes_rung = {}
            return "off", None
        period = minutes * 60.0
        if self._last_ring is not None and now - self._last_ring < period:
            return "rang within the last period", None
        parked = self._parked(facts)
        reason = _reason(facts, period, parked, time.time() if now_epoch is None else now_epoch)
        obs = facts.chief
        if reason is None or obs is None:
            self._unknown_since = None
            if facts.startable is False:
                return "no startable row", None
            return ("slots wait for the autopilot" if facts.slots_held else "nothing waiting"), None
        if obs.blocked:
            return obs.blocked, None
        if obs.idle is not True:
            return ("chief status unknown" if obs.idle is None
                    else f"chief not idle ({obs.status})"), None
        if obs.dirty is True:
            self._unknown_since = None
            return "composer dirty", None
        if obs.dirty is None:
            if self._unknown_since is None:
                self._unknown_since = now
            if now - self._unknown_since < period:
                return "composer unknown", None
            reason += f"; composer unknown for {(now - self._unknown_since) / 60:.0f} min"
        self._unknown_since = None
        self._last_ring = now
        self._lanes_rung.update({lane.sid: lane.ended_at for lane in parked})
        return "ring", reason


async def tick_once(
    cfg: Any,
    check: Fallback,
    skips: Any,
    *,
    now: Callable[[], float] = time.monotonic,
    observe_fn: Callable[[Any], Awaitable[Facts]] = observe,
    ring_fn: Callable[..., Awaitable[str]] = chief_doorbell.ring,
) -> str:
    """One check. Returns the ring's outcome (:func:`chief_doorbell.ring`) or the skip reason."""
    tick_now = now()
    minutes = fallback_minutes(cfg) if cfg is not None else 0
    if minutes <= 0:
        check.decide(Facts(oldest_age=None, queued=None), 0, tick_now)
        skips.note("off", None, tick_now)
        return "off"
    try:
        facts = await observe_fn(cfg)
    except Exception as exc:  # noqa: BLE001 — a failed read is a skip, never a crash
        reason = f"observe failed: {exc}"
        skips.note(reason, None, tick_now)
        return reason
    decision, why = check.decide(facts, minutes, tick_now)
    if decision != "ring":
        skips.note(decision, facts.chief, tick_now)
        return decision
    skips.reset()
    return await ring_fn(cfg, facts.chief, f"fallback ({why})", log=logger)


async def tick_pass(
    cfg: Any,
    check: Fallback,
    skips: Any,
    reminders: ReminderCheck,
    *,
    startable: Optional[StartableCheck] = None,
    autopilot: Optional[AutopilotCheck] = None,
    utc_now: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
    observe_fn: Callable[..., Awaitable[Facts]] = observe,
) -> None:
    """One pass of the loop: one plan read, the fallback ring, the due
    reminders, then the autopilot. A failure of one step never costs another
    its turn."""
    plan = None
    if cfg is not None:
        plan = await run_on(BOARD_FILES, read_plan_index, Path(cfg.chief_plan_file))
    read: List[Facts] = []

    async def observe_and_keep(c: Any) -> Facts:
        facts = await observe_fn(c, plan=plan, startable=startable, autopilot=autopilot)
        read.append(facts)
        return facts

    try:
        await tick_once(cfg, check, skips, observe_fn=observe_and_keep)
    except Exception:  # noqa: BLE001 — never take the lifespan down
        logger.exception("❌ chief fallback tick failed")
    if plan is None:
        return
    try:
        await run_on(OUTBOUND, reminders.step, str(cfg.fleet_config_dir), str(cfg.chief_plan_file),
                     plan, utc_now())
    except Exception:  # noqa: BLE001 — never take the lifespan down
        logger.exception("❌ chief reminder step failed")
    if autopilot is None:
        return
    try:
        await run_on(OUTBOUND, autopilot.step, cfg, slot_reading(read[-1] if read else None), logger)
    except Exception:  # noqa: BLE001 — never take the lifespan down
        logger.exception("❌ chief autopilot step failed")


async def tick_forever(app: Any, autopilot: Optional[AutopilotCheck] = None) -> None:
    """The lifespan loop. Reads ``app.state.webapp_config`` every check.
    ``autopilot`` is shared with the doorbell, so both bells see its passes."""
    check = Fallback()
    skips = chief_doorbell.SkipLog("fallback", logger)
    reminders = ReminderCheck()
    startable = StartableCheck()
    autopilot = autopilot or AutopilotCheck()
    while True:
        try:
            await tick_pass(getattr(app.state, "webapp_config", None), check, skips, reminders,
                            startable=startable, autopilot=autopilot)
        except Exception:  # noqa: BLE001 — never take the lifespan down
            logger.exception("❌ chief tick failed")
        await asyncio.sleep(30.0)  # TICK_SECONDS, a literal for the request-budget scan

"""Run fleet-config's ``chief_ops.py autopilot`` from the chief tick.

The verb closes out a finished chief lane (verify, stop, plan row merged,
sweep, ack) and then drains the plan into free slots, all without the chief
model; its rules and rails live in fleet-config (``skills/_lib/chief/autopilot.py``,
contract in fleet-config ``docs/chief-mailbox.md``). This module only decides
when a pass is worth a process and logs what it said. It never reads or writes
the plan, the mailbox claims or the journal itself.

Settings > Chief > Autopilot (``chief_autopilot``) picks the mode: ``off``
spawns nothing, ``dry-run`` passes ``--dry-run`` (the verb journals what it
would do and changes nothing), ``on`` runs it for real. Any other stored value
reads as ``off``.

A pass is worth a process when a ``turn-end`` or ``session-end`` event sits in
the mailbox root that no finished pass has seen yet, or when the fallback tick
read free worker slots beside a queued row it could not rule out (re-asked at
most every :data:`RECHECK_SECONDS` while that reading stays the same). A pass
that times out, crashes, exits non-zero or prints no ``AUTOPILOT=`` line is
``unknown``: it is logged with its reason, never read as done, and tried
again after :data:`RECHECK_SECONDS` rather than on the next tick. The tick runs one pass at a time,
so the launcher never has two in flight; a chief running the verb by hand at
the same moment loses or wins each event by the mailbox's atomic claim.

With ``on``, the bells ring the chief only for what a pass left
(:meth:`AutopilotCheck.held_events`, :meth:`AutopilotCheck.holds_slot_ring`).
A worker event no finished pass has seen yet is *held*: the doorbell and the
fallback do not count it, so an event the pass closes out never rings. Once a
pass has finished, done or unknown, every event it ran for counts again, so an
event it left (a question, a missing check, a failed verify) rings as before. A
hold ends after :data:`HOLD_SECONDS` whatever happened, so a pass that never
runs cannot keep an event from the chief. Free slots beside a queued row are
held the same way until a pass has run with that exact reading: a reading that
outlives the pass means the drain left the slots idle, and that is the chief's
call. ``off`` and ``dry-run`` hold nothing.
"""

from __future__ import annotations

import json
import logging
import os
import re
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, FrozenSet, Iterable, List, Optional, Tuple

from src.chief.planning.reminders import run_chief_ops
from src.webapp_settings.values import (
    DEFAULT_CHIEF_AUTOPILOT,
    VALID_CHIEF_AUTOPILOT_MODES,
)

logger = logging.getLogger(__name__)

MODES = VALID_CHIEF_AUTOPILOT_MODES
DEFAULT_MODE = DEFAULT_CHIEF_AUTOPILOT
#: Event kinds the verb can close out; every other kind is the chief's.
WORKER_KINDS = frozenset({"turn-end", "session-end"})
#: One pass reads GitHub per event, verifies, stops, sweeps and drains, and may
#: poll the Board up to 60 s for an unconfirmed dispatch; room for a loaded box.
CLI_TIMEOUT_SECONDS = 300.0
#: How soon an unchanged free-slot reading, or a pass that ended unknown, is
#: asked again. The startable check re-reads GitHub on the same beat.
RECHECK_SECONDS = 300.0
#: The longest a worker event is kept from the bells: room for a pass already
#: in flight to time out and the next one, started on the following tick, to
#: time out too.
HOLD_SECONDS = 2 * CLI_TIMEOUT_SECONDS + 60.0

_SUMMARY = "AUTOPILOT="
_EVENT_SUFFIX = ".json"
_EVENT_STAMP = re.compile(r"^(\d+)-.+\.json$")

#: ``(free slots, queued rows, startable)`` as the fallback tick read them;
#: ``None`` when it read no slots this tick.
SlotReading = Optional[Tuple[int, int, Optional[bool]]]


def autopilot_mode(cfg: Any) -> str:
    """The ``chief_autopilot`` switch; anything but a known mode reads as off."""
    value = getattr(cfg, "chief_autopilot", DEFAULT_MODE)
    return value if isinstance(value, str) and value in MODES else DEFAULT_MODE


def checked_mode(raw: Any) -> str:
    """The value to store from a Settings save, or ``ValueError``."""
    if isinstance(raw, str) and raw.strip().lower() in MODES:
        return raw.strip().lower()
    raise ValueError(f"chief_autopilot must be one of {MODES}; got {raw!r}")


def cli_args(mode: str, plan_file: str, inbox_dir: str) -> List[str]:
    """The verb's arguments for ``mode`` (``dry-run`` or ``on``)."""
    args = ["autopilot", "--plan-file", plan_file, "--inbox", inbox_dir]
    return args + ["--dry-run"] if mode == "dry-run" else args


def _run_pass(fleet_config_dir: str, args: List[str]) -> Tuple[int, str, str]:
    """One pass of the verb. Tests pass their own runner instead."""
    return run_chief_ops(fleet_config_dir, args, timeout=CLI_TIMEOUT_SECONDS)


def outcome(code: int, out: str, err: str) -> Tuple[Optional[str], Optional[str]]:
    """``(summary line, why it is unknown)`` for one finished run.

    Done only on exit 0 with an ``AUTOPILOT=done|dry-run`` line; the verb exits
    1 when an event or its drain read as unknown."""
    summary = next((line for line in out.splitlines() if line.startswith(_SUMMARY)), None)
    if summary is None:
        detail = (err.strip().splitlines() or ["no output"])[-1]
        return None, f"exited {code} with no {_SUMMARY} line: {detail}"
    if code != 0:
        return summary, f"exited {code}"
    return summary, None


class AutopilotCheck:
    """The autopilot step of the chief tick; remembers what the last pass was run for.

    The doorbell asks :meth:`held_events` from its own pool while a pass runs on
    another, so the state both read sits under one lock, never held across a
    file read or the pass itself."""

    def __init__(self, clock: Callable[[], float] = time.monotonic,
                 run: Callable[[str, List[str]], Tuple[int, str, str]] = _run_pass) -> None:
        self._clock = clock
        self._run = run
        self._lock = threading.Lock()
        self._kinds: Dict[str, Optional[str]] = {}
        self._seen_events: FrozenSet[str] = frozenset()
        self._seen_slots: SlotReading = None
        self._last_pass: Optional[float] = None
        self._last_unknown = False
        #: The worker events and the slot reading the last *finished* pass ran for.
        self._settled_events: FrozenSet[str] = frozenset()
        self._settled_slots: SlotReading = None

    def _worker_names(self, inbox_dir: Path, names: Iterable[str]) -> FrozenSet[str]:
        """Those of ``names`` (root event files) whose kind the verb can close.

        Each file is read once; one claimed meanwhile, or junk, has no kind."""
        names = set(names)
        with self._lock:
            unread = names - self._kinds.keys()
        read: Dict[str, Optional[str]] = {}
        for name in unread:
            try:
                event = json.loads((inbox_dir / name).read_text(encoding="utf-8"))
            except (OSError, ValueError):
                event = None
            read[name] = event.get("kind") if isinstance(event, dict) else None
        with self._lock:
            self._kinds.update(read)
            self._kinds = {name: kind for name, kind in self._kinds.items() if name in names}
            return frozenset(name for name, kind in self._kinds.items() if kind in WORKER_KINDS)

    def _worker_events(self, inbox_dir: Path) -> FrozenSet[str]:
        """Root event names whose kind the verb can close."""
        try:
            with os.scandir(inbox_dir) as entries:
                names = {e.name for e in entries if e.name.endswith(_EVENT_SUFFIX)
                         and not e.name.startswith(".") and e.is_file()}
        except FileNotFoundError:
            names = set()
        return self._worker_names(inbox_dir, names)

    def held_events(self, cfg: Any, names: Iterable[str], now_ms: int) -> FrozenSet[str]:
        """Those of the root event ``names`` the bells leave to the pass for now.

        Only with ``on``: a worker event no finished pass has seen, published
        less than :data:`HOLD_SECONDS` ago. A name with no time stamp has no age
        to bound the hold, so it is never held."""
        if autopilot_mode(cfg) != "on":
            return frozenset()
        names = set(names)
        recent = {name for name in names
                  if (match := _EVENT_STAMP.match(name)) is not None
                  and now_ms - int(match.group(1)) < HOLD_SECONDS * 1000}
        if not recent:
            return frozenset()
        # All of ``names``, not just the recent ones: the kind cache keeps
        # exactly the root's names, so a partial list would evict the rest.
        workers = self._worker_names(Path(cfg.chief_inbox_dir), names)
        with self._lock:
            settled = self._settled_events
        return frozenset((workers & recent) - settled)

    def holds_slot_ring(self, cfg: Any, slots: SlotReading) -> bool:
        """Whether free slots beside a queued row wait for a pass before they ring.

        Only with ``on``, and only until a pass has finished with this exact
        reading: the same reading after it means the drain left the slots idle."""
        if autopilot_mode(cfg) != "on" or not (slots and slots[0] and slots[1]):
            return False
        with self._lock:
            return slots != self._settled_slots

    def _due(self, events: FrozenSet[str], slots: SlotReading) -> Optional[str]:
        """Why a pass is worth a process now, or ``None``."""
        if events - self._seen_events:
            return f"{len(events - self._seen_events)} new worker event(s)"
        slot_reason = bool(slots and slots[0] and slots[1] and slots[2] is not False)
        if not (events or slot_reason):
            return None
        stale = self._last_pass is None or self._clock() - self._last_pass >= RECHECK_SECONDS
        if self._last_unknown and stale:
            return "retry after unknown"
        if slot_reason and (slots != self._seen_slots or stale):
            return f"{slots[0]} free slot(s) while {slots[1]} plan row(s) queued"
        return None

    def step(self, cfg: Any, slots: SlotReading, log: logging.Logger = logger) -> str:
        """One check: ``"off"``, ``"quiet"``, ``"done"`` or ``"unknown"``."""
        mode = autopilot_mode(cfg)
        if mode == "off":
            return "off"
        events = self._worker_events(Path(cfg.chief_inbox_dir))
        why = self._due(events, slots)
        if why is None:
            return "quiet"
        self._last_pass = self._clock()
        self._seen_events = events
        self._seen_slots = slots
        args = cli_args(mode, str(cfg.chief_plan_file), str(cfg.chief_inbox_dir))
        try:
            code, out, err = self._run(str(cfg.fleet_config_dir), args)
            summary, unknown = outcome(code, out, err)
        except (OSError, subprocess.SubprocessError) as exc:
            summary, unknown = None, f"did not finish ({type(exc).__name__}: {exc})"
        finally:
            with self._lock:
                # Whatever the pass left of these is the chief's from now on.
                self._settled_events = events
                self._settled_slots = slots
        self._last_unknown = unknown is not None
        if unknown is not None:
            log.warning("⚠️ chief autopilot (%s, %s) unknown: %s%s", mode, why, unknown,
                        f"; {summary}" if summary else "")
            return "unknown"
        log.info("🤖 chief autopilot (%s, %s): %s", mode, why, summary)
        return "done"

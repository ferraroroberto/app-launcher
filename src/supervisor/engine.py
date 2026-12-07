"""The restart-once-then-flag state machine, with no I/O of its own.

Per part, an incident runs from the first confirmed ``down`` to the next
confirmed ``ok``:

1. ``down`` starts a grace period (:data:`DOWN_GRACE_SECONDS`), so a part that
   restarts itself is not taken for a dead one.
2. Still ``down`` after it: a part with a restart recipe is restarted once and
   gets another grace period to come back; a part without one is flagged.
3. Still ``down`` after the restart's grace: flagged. Nothing restarts it
   again until it has been ``ok``.

``ok`` closes the incident and clears the flag. ``unknown`` changes nothing.
Each change of state, each restart and each flag is returned as a
:class:`Change` for the caller to log, so an incident is diagnosable.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional

from src.supervisor import DOWN, OK, Probe

# Long enough that a host respawned by the tray or a server restarting itself
# is not taken for a dead one; short enough that a dead part is flagged within
# a few minutes.
DOWN_GRACE_SECONDS = 120.0
RESTART_DID_NOT_HELP = "; one automatic restart did not bring it back"
RESTART_REFUSED = "; its automatic restart was refused"


@dataclass(frozen=True)
class Part:
    """One supervised part. ``restart`` runs its own recipe and returns whether
    the recipe accepted the restart; ``None`` means the part is flag-only."""
    id: str
    label: str
    probe: Callable[[], Probe]
    restart: Optional[Callable[[], bool]] = None
    recover: str = ""


@dataclass
class Record:
    """What the engine remembers of one part between ticks."""
    state: Optional[str] = None
    down_since: Optional[float] = None
    restarted_at: Optional[float] = None
    flag: Optional[str] = None


@dataclass(frozen=True)
class Change:
    """One event worth a log line: ``state``, ``restart`` or ``flag``."""
    part_id: str
    kind: str
    detail: str


@dataclass
class Engine:
    records: Dict[str, Record] = field(default_factory=dict)

    def step(self, part: Part, probe: Probe, now: float) -> List[Change]:
        """Fold one probe into the part's record; restarts through ``part.restart``."""
        rec = self.records.setdefault(part.id, Record())
        changes: List[Change] = []
        if probe.state != rec.state:
            changes.append(Change(part.id, "state", f"{rec.state or 'new'} -> {probe.state}: {probe.reason}"))
            rec.state = probe.state
        if probe.state == OK:
            rec.down_since = rec.restarted_at = rec.flag = None
            return changes
        if probe.state != DOWN or rec.flag is not None:
            return changes
        if rec.down_since is None:
            rec.down_since = now
        since = rec.restarted_at if rec.restarted_at is not None else rec.down_since
        if now - since < DOWN_GRACE_SECONDS:
            return changes
        if part.restart is not None and rec.restarted_at is None:
            rec.restarted_at = now
            accepted = part.restart()
            changes.append(Change(part.id, "restart", "accepted" if accepted else "refused"))
            if accepted:
                return changes
            rec.flag = probe.reason + RESTART_REFUSED
        elif part.restart is not None:
            rec.flag = probe.reason + RESTART_DID_NOT_HELP
        else:
            rec.flag = probe.reason
        changes.append(Change(part.id, "flag", rec.flag))
        return changes

    def flag(self, part_id: str) -> Optional[str]:
        rec = self.records.get(part_id)
        return rec.flag if rec else None

    def forget_except(self, part_ids: List[str]) -> None:
        """Drop the records of parts no longer supervised (a removed bot)."""
        for gone in set(self.records) - set(part_ids):
            del self.records[gone]

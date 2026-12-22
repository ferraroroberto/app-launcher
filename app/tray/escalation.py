"""The step after a self-heal restart that did not work.

:mod:`app.tray.self_heal` restarts a dead or wedged webapp. When that restart
raises, or the webapp still does not answer :data:`ESCALATE_AFTER_S` later, this
module force-restarts the webapp process the tray owns, once per incident and
inside the same hourly cap. Each forced restart leaves dated ``FORCE-RESTART``
lines in ``webapp/watchdog.log``, one short record for Settings > Diagnostics
and one alert, sent when it is known whether the webapp came back.

An incident runs from the first failed probe to the next answered one.
"""

from __future__ import annotations

import time
from datetime import datetime, timedelta
from typing import Callable, Optional, Tuple

from app.tray.self_heal import RestartBudget
from app.tray.watchdog import DEFAULT_INTERVAL_S
from src.monitoring import heal_incidents
from src.monitoring.heal_incidents import (
    CAME_BACK,
    NOT_BACK,
    PENDING,
    RESTART_FAILED,
    Incident,
)

# The respawn guard's startup window: a slow boot takes minutes to bind, and a
# child stopped sooner might only have been starting.
ESCALATE_AFTER_S = 300.0
# A stall is dumped up to a minute or so before the first probe fails.
_STALL_LEAD_S = 120.0

_ALERT_OUTCOME = {
    CAME_BACK: "It is answering again.",
    NOT_BACK: "It is still not answering.",
    RESTART_FAILED: "The forced restart failed too.",
}


class Escalation:
    """One webapp's forced restart. ``force`` returns the pids it stopped and started, or raises."""

    def __init__(
        self,
        force: Callable[[], Tuple[Optional[int], int]],
        budget: RestartBudget,
        log: Callable[[str], None],
        alert: Callable[[str, str], None],
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._force = force
        self._budget = budget
        self._log = log
        self._alert = alert
        self._clock = clock
        self._reset()

    def _reset(self) -> None:
        self._restarted_at: Optional[float] = None
        self._error: Optional[BaseException] = None
        self._incident: Optional[Incident] = None
        self._forced_at = 0.0
        self._capped = False

    def heal_ran(self, error: Optional[BaseException]) -> None:
        """An ordinary self-heal restart ran; ``error`` is what it raised."""
        self._restarted_at = self._clock()
        self._error = error

    def on_failing(self, health: str, failures: int) -> bool:
        """One failed probe. True while a forced restart is running its course,
        when the ordinary self-heal must keep its hands off."""
        if self._incident is not None:
            if self._incident.outcome != PENDING:
                return False
            if self._clock() - self._forced_at >= ESCALATE_AFTER_S:
                self._settle(NOT_BACK)
            return True
        trigger = self._trigger()
        if trigger is None:
            return False
        capped = self._budget.cap_reason()
        if capped is not None:
            if not self._capped:
                self._capped = True
                self._log(f"FORCE-RESTART webapp deferred ({trigger}): {capped}")
            return False
        self._run(trigger, health, failures)
        return True

    def recovered(self) -> None:
        """The webapp answers again: settle what was open and start afresh."""
        if self._incident is not None:
            # A late recovery corrects the record; its alert has already gone out.
            self._settle(CAME_BACK, alert=self._incident.outcome == PENDING)
        self._reset()

    def _trigger(self) -> Optional[str]:
        if self._error is not None:
            return "self-heal restart failed"
        if self._restarted_at is None:
            return None
        waited = self._clock() - self._restarted_at
        if waited < ESCALATE_AFTER_S:
            return None
        return f"still not answering {waited / 60:.0f} min after a restart"

    def _run(self, trigger: str, health: str, failures: int) -> None:
        now = datetime.now()
        failing_s = failures * DEFAULT_INTERVAL_S
        incident = self._incident = Incident(
            at=now.isoformat(timespec="seconds"),
            trigger=trigger,
            health=health,
            failed_probes=failures,
            error=_error_text(self._error),
            stall_frame=heal_incidents.last_stall_frame(now - timedelta(seconds=failing_s + _STALL_LEAD_S)),
        )
        self._budget.record()
        self._forced_at = self._clock()
        self._log(f"FORCE-RESTART webapp ({trigger}; {failures} failed probes, health={health})")
        try:
            incident.pid_stopped, incident.pid_started = self._force()
        except Exception as exc:  # noqa: BLE001 -- recorded and alerted, never raised into the watchdog thread
            incident.error = _error_text(exc)
            self._settle(RESTART_FAILED)
            return
        self._log(f"FORCE-RESTART webapp stopped pid {incident.pid_stopped}, started pid {incident.pid_started}")
        self._save()

    def _settle(self, outcome: str, *, alert: bool = True) -> None:
        incident = self._incident
        incident.outcome = outcome
        incident.settled_at = datetime.now().isoformat(timespec="seconds")
        after_s = self._clock() - self._forced_at
        reason = f": {incident.error}" if outcome == RESTART_FAILED else ""
        self._log(f"FORCE-RESTART webapp outcome={outcome} after {after_s:.0f}s, pid {incident.pid_started}{reason}")
        self._save()
        if alert:
            detail = [f"Why: {incident.trigger}, {incident.failed_probes} failed checks.", _ALERT_OUTCOME[outcome]]
            if incident.error:
                detail.append(incident.error)
            self._alert(f"Launcher webapp force-restarted at {incident.at[11:16]}", "\n".join(detail))

    def _save(self) -> None:
        try:
            heal_incidents.save(self._incident)
        except OSError as exc:
            self._log(f"FORCE-RESTART record not saved: {type(exc).__name__}: {exc}")


def _error_text(exc: Optional[BaseException]) -> str:
    return "" if exc is None else f"{type(exc).__name__}: {exc}"[:200]

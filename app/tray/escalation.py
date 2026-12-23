"""The step after a self-heal restart that did not work.

:mod:`app.tray.self_heal` restarts a dead or wedged webapp. When that restart
raises, or the webapp still does not answer :data:`ESCALATE_AFTER_S` later, this
module force-restarts the webapp process the tray owns, once per incident and
inside the same hourly cap. Each forced restart leaves dated ``FORCE-RESTART``
lines in ``webapp/watchdog.log``, one short record for Settings > Diagnostics
and one alert, sent when it is known whether the webapp came back. The record
names the likely cause, from the evidence read before each restart and again
when the forced one did not help.

An incident runs from the first failed probe to the next answered one.
"""

from __future__ import annotations

import logging
import time
from datetime import datetime, timedelta
from typing import Any, Callable, Dict, List, Optional, Tuple

from app.tray.self_heal import ReplacementExited, RestartBudget
from app.tray.watchdog import DEFAULT_INTERVAL_S
from src.monitoring import failure_cause, heal_incidents
from src.monitoring.failure_cause import Cause, duration
from src.monitoring.failure_evidence import CpuTrail
from src.monitoring.heal_incidents import (
    CAME_BACK,
    NOT_BACK,
    PENDING,
    RESTART_FAILED,
    Incident,
)

logger = logging.getLogger(__name__)

# The respawn guard's startup window: a slow boot takes minutes to bind, and a
# child stopped sooner might only have been starting.
ESCALATE_AFTER_S = 300.0
# A stall is dumped up to a minute or so before the first probe fails.
_STALL_LEAD_S = 120.0

# The evidence bundles of one record, oldest first.
BEFORE_RESTART = "before the restart"
BEFORE_FORCED_RESTART = "before the forced restart"
AFTER_FORCED_RESTART = "after the forced restart"

_ALERT_OUTCOME = {
    CAME_BACK: "It is answering again.",
    NOT_BACK: "It is still not answering.",
    RESTART_FAILED: "The forced restart failed too.",
}


class Escalation:
    """One webapp's forced restart. ``force`` returns the pids it stopped and started, or
    raises; ``capture(since, busy_for_s)`` reads the evidence now."""

    def __init__(
        self,
        force: Callable[[], Tuple[Optional[int], int]],
        budget: RestartBudget,
        log: Callable[[str], None],
        alert: Callable[[str, str], None],
        capture: Callable[[datetime, float], Dict[str, Any]],
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._force = force
        self._budget = budget
        self._log = log
        self._alert = alert
        self._capture = capture
        self._cpu = CpuTrail()
        self._clock = clock
        self._reset()

    def _reset(self) -> None:
        self._restarted_at: Optional[float] = None
        self._error: Optional[BaseException] = None
        self._incident: Optional[Incident] = None
        self._forced_at = 0.0
        self._capped = False
        self._since: Optional[datetime] = None
        self._evidence: Dict[str, Dict[str, Any]] = {}
        self._causes: List[Cause] = []
        self._cpu.reset()

    def failing(self, failures: int) -> None:
        """One more failed probe, the ``failures``-th in a row: called once for each."""
        self._cpu.note()
        if self._since is None:
            self._since = datetime.now() - timedelta(seconds=failures * DEFAULT_INTERVAL_S + _STALL_LEAD_S)

    def before_restart(self) -> None:
        """The self-heal is about to restart the webapp: keep what it looked like while failing."""
        if BEFORE_RESTART not in self._evidence:
            self._causes.append(failure_cause.classify(self._look(BEFORE_RESTART)))
            self._log(f"EVIDENCE before the restart: {self._causes[-1].text}")

    def _look(self, moment: str) -> Dict[str, Any]:
        try:
            seen = self._capture(self._since or datetime.now(), self._cpu.busy_for_s())
        except Exception as exc:  # noqa: BLE001 -- a restart never waits on its own evidence
            logger.warning(f"⚠️ restart evidence not captured: {type(exc).__name__}: {exc}")
            seen = {}
        self._evidence[moment] = seen
        # A stall dumped from here on belongs to the webapp the next restart starts.
        self._since = datetime.now()
        return seen

    def _cause(self) -> str:
        """Why the webapp stopped answering: the earliest evidence that settles it."""
        settled = (cause for cause in self._causes if cause.code != failure_cause.UNKNOWN)
        return next(settled, self._causes[0]).text if self._causes else ""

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
        return f"first restart did not help in {duration(waited)}"

    def _run(self, trigger: str, health: str, failures: int) -> None:
        seen = self._look(BEFORE_FORCED_RESTART)
        # After a restart that raised, the webapp is gone because the launcher stopped it:
        # that says nothing about why it had stopped answering.
        if self._error is None or not self._causes:
            self._causes.append(failure_cause.classify(seen))
        if self._error is None:
            trigger = f"{trigger}: {failure_cause.still_failing(seen)}"
        now = datetime.now()
        failing_s = failures * DEFAULT_INTERVAL_S
        incident = self._incident = Incident(
            at=now.isoformat(timespec="seconds"),
            trigger=trigger,
            health=health,
            failed_probes=failures,
            error=_error_text(self._error),
            stall_frame=heal_incidents.last_stall_frame(now - timedelta(seconds=failing_s + _STALL_LEAD_S)),
            cause=self._cause(),
            evidence=self._evidence,
        )
        self._budget.record()
        self._forced_at = self._clock()
        self._log(f"FORCE-RESTART webapp ({trigger}; {failures} failed probes, health={health})")
        self._log(f"FORCE-RESTART webapp likely cause: {incident.cause}")
        try:
            incident.pid_stopped, incident.pid_started = self._force()
        except Exception as exc:  # noqa: BLE001 -- recorded and alerted, never raised into the watchdog thread
            if not isinstance(exc, ReplacementExited):
                self._budget.uncount_last()
            incident.error = _error_text(exc)
            self._settle(RESTART_FAILED)
            return
        self._log(f"FORCE-RESTART webapp stopped pid {incident.pid_stopped}, started pid {incident.pid_started}")
        self._save()

    def _settle(self, outcome: str, *, alert: bool = True) -> None:
        incident = self._incident
        after_s = self._clock() - self._forced_at
        incident.still = "" if outcome == CAME_BACK else failure_cause.still_failing(self._look(AFTER_FORCED_RESTART))
        incident.outcome = outcome
        incident.settled_at = datetime.now().isoformat(timespec="seconds")
        reason = f": {incident.error}" if outcome == RESTART_FAILED else ""
        self._log(f"FORCE-RESTART webapp outcome={outcome} after {after_s:.0f}s, pid {incident.pid_started}{reason}")
        if incident.still:
            self._log(f"FORCE-RESTART webapp still failing: {incident.still}")
        self._save()
        if alert:
            detail = [
                f"{incident.cause}.",
                f"Why now: {incident.trigger}, {incident.failed_probes} failed checks.",
                _ALERT_OUTCOME[outcome],
            ]
            if incident.still:
                detail.append(f"Still failing: {incident.still}.")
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

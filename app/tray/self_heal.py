"""Bounded self-heal for the services the tray watches.

The tray's :class:`~app.tray.watchdog.HealthWatchdog` says *that* a service
stopped answering; this module decides *whether* to restart it now and keeps
a restart from turning into a crash loop. Two rules:

* **Wait out a wedge that may clear itself.** A webapp that still holds its
  port but does not answer ``/healthz`` has historically recovered on its own
  within minutes (event-loop stalls under host load), so it gets a grace
  period. A webapp with nothing listening will not come back by itself and is
  restarted at the alert.
* **Never faster than the budget.** Each attempt doubles the wait before the
  next one, and an hourly cap stops a webapp that exits immediately from
  being respawned forever. A restart that started nothing is not counted: it
  cannot crash-loop, and a wait would only stretch the outage, so the next
  failed probe tries again.

Every decision leaves a ``SELF-HEAL`` line in ``webapp/watchdog.log`` through
the injected ``log`` callable, so the next wedge is diagnosable from disk.
"""

from __future__ import annotations

import logging
import time
import traceback
from collections import deque
from typing import Callable, Deque, Optional

from app.webapp.manager import HEALTH_ANSWERING, HEALTH_DOWN, HEALTH_TLS_REJECTED

logger = logging.getLogger(__name__)

# Extra failed probes (60 s apart) a bound-but-silent webapp gets after the
# alert before it is restarted. The self-clearing wedges on record cleared
# within 7 minutes of the alert; 10 leaves headroom over that.
WEDGE_GRACE_PROBES = 10
DEFAULT_MAX_PER_HOUR = 3
DEFAULT_BASE_BACKOFF_S = 120.0
DEFAULT_MAX_BACKOFF_S = 1800.0
_HOUR_S = 3600.0
# A chained traceback of a failed restart is 20 to 40 lines; past that the middle goes.
MAX_TRACEBACK_LINES = 40


class ReplacementExited(RuntimeError):
    """The replacement was started and ended at once: a crash, so it counts against the budget."""


def failure_detail(exc: BaseException) -> str:
    """``exc`` for the log: its type and text, the OS error codes in its chain, its traceback.

    A ``SystemError: ... returned a result with an exception set`` only wraps
    the error that matters, so the codes come from every exception in the chain.
    """
    head = [f"{type(exc).__name__}: {exc}"]
    link: Optional[BaseException] = exc
    seen: set[int] = set()
    while link is not None and id(link) not in seen:
        seen.add(id(link))
        if isinstance(link, OSError):
            head.append(
                f"  {type(link).__name__} errno={link.errno} winerror={getattr(link, 'winerror', None)}"
            )
        link = link.__cause__ or link.__context__
    trace = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__)).splitlines()
    if len(trace) > MAX_TRACEBACK_LINES:
        # Both ends stay: the first error of the chain opens it, the raised one closes it.
        half = MAX_TRACEBACK_LINES // 2
        cut = len(trace) - 2 * half + 1
        trace = [*trace[:half], f"... {cut} lines left out ...", *trace[-(half - 1):]]
    # Indented, so no line of the message reads as a log line of its own.
    return "\n".join(head + [f"  {line}" for line in trace])


def should_heal_webapp(health: str, failures: int, failures_to_alert: int) -> bool:
    """Whether a failing webapp is due a restart on this probe.

    ``down`` (nothing listening) is due at once; ``bound_not_answering`` only
    after :data:`WEDGE_GRACE_PROBES` more failures, since it may clear on its
    own; ``answering`` and ``tls_rejected`` never: in both a process is there and talking.
    """
    if health in (HEALTH_ANSWERING, HEALTH_TLS_REJECTED):
        return False
    if health == HEALTH_DOWN:
        return True
    return failures >= failures_to_alert + WEDGE_GRACE_PROBES


class RestartBudget:
    """Exponential back-off between attempts plus a sliding hourly cap.

    ``reset()`` (called when the service answers again) clears the back-off
    streak but keeps the hourly history, so a service that flaps up and
    down still cannot be restarted more than ``max_per_hour`` times an hour.
    """

    def __init__(
        self,
        max_per_hour: int = DEFAULT_MAX_PER_HOUR,
        base_backoff_s: float = DEFAULT_BASE_BACKOFF_S,
        max_backoff_s: float = DEFAULT_MAX_BACKOFF_S,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._max_per_hour = max_per_hour
        self._base_backoff_s = base_backoff_s
        self._max_backoff_s = max_backoff_s
        self._clock = clock
        self._attempts: Deque[float] = deque()
        self._streak = 0

    def blocked_reason(self) -> Optional[str]:
        """``None`` when an attempt may run now, else why it may not."""
        capped = self.cap_reason()
        if capped is not None:
            return capped
        now = self._clock()
        if self._streak and self._attempts:
            backoff = min(
                self._base_backoff_s * 2 ** (self._streak - 1), self._max_backoff_s
            )
            remaining = backoff - (now - self._attempts[-1])
            if remaining > 0:
                return f"backing off {backoff:.0f}s after attempt {self._streak}, {remaining:.0f}s left"
        return None

    def cap_reason(self) -> Optional[str]:
        """Why the hourly cap alone forbids an attempt now, or ``None``."""
        now = self._clock()
        while self._attempts and now - self._attempts[0] >= _HOUR_S:
            self._attempts.popleft()
        if len(self._attempts) < self._max_per_hour:
            return None
        wait = _HOUR_S - (now - self._attempts[0])
        return (
            f"hourly cap reached ({self._max_per_hour} attempts in the last "
            f"hour), next allowed in {wait:.0f}s"
        )

    def record(self) -> None:
        self._attempts.append(self._clock())
        self._streak += 1

    def uncount_last(self) -> None:
        """The attempt just recorded started nothing: the next may run at once."""
        self._attempts.pop()
        self._streak -= 1

    def reset(self) -> None:
        self._streak = 0


class SelfHealer:
    """Run one service's restart action inside its :class:`RestartBudget`.

    ``action`` returns a short outcome string for the log, or raises. A raise
    other than :class:`ReplacementExited` means nothing was started, so the
    attempt is not counted and the next failed probe retries.
    """

    def __init__(
        self,
        name: str,
        action: Callable[[], str],
        budget: RestartBudget,
        log: Callable[[str], None],
    ) -> None:
        self._name = name
        self._action = action
        self._budget = budget
        self._log = log
        self._deferral_logged = False
        # What the last attempt raised; the forced restart keys on it.
        self.last_error: Optional[BaseException] = None
        self._last_failure = ""

    def attempt(self, trigger: str) -> bool:
        """Restart if the budget allows. Returns True when the action ran."""
        reason = self._budget.blocked_reason()
        if reason is not None:
            # One line per deferral streak, not one per 60 s probe.
            if not self._deferral_logged:
                self._deferral_logged = True
                self._log(f"SELF-HEAL {self._name} deferred ({trigger}): {reason}")
            return False
        self._deferral_logged = False
        self._budget.record()
        self.last_error = None
        self._log(f"SELF-HEAL {self._name} restarting ({trigger})")
        try:
            outcome = self._action()
        except Exception as exc:  # noqa: BLE001 — a failed restart is logged, never raised into the watchdog thread
            self.last_error = exc
            if not isinstance(exc, ReplacementExited):
                self._budget.uncount_last()
            # A retry a minute later that fails the same way needs no second traceback.
            failure = f"{type(exc).__name__}: {exc}"
            detail = f"{failure} (as before)" if failure == self._last_failure else failure_detail(exc)
            self._last_failure = failure
            self._log(f"SELF-HEAL {self._name} restart failed: {detail}")
            return True
        self._last_failure = ""
        self._log(f"SELF-HEAL {self._name} {outcome}")
        return True

    def recovered(self) -> None:
        self._budget.reset()
        self._deferral_logged = False
        self._last_failure = ""

"""Slow-request breadcrumbs and the webapp's log files.

The webapp runs under ``--log-level warning``, so its own output says nothing
about requests when :8445 wedges. The vendored ``RequestTimingMiddleware`` (``src/request_timing.py``) leaves one,
configured here by :func:`request_timing_options`, in ``webapp/slow-requests.log``:

* one line per request slower than ``LAUNCHER_SLOW_REQUEST_S`` (default 3 s);
* one line per request over its class's budget (``src/request_health/__init__.py``'s
  table): "over budget" past the soft limit, "budget breach" past the hard one;
* on every such line, where the time went: ``queue_ms``, ``worker_ms``,
  ``total_ms`` and the ``pool`` name, which is also what ``Server-Timing`` carries;
* a rate-limited in-flight line when more than ``LAUNCHER_INFLIGHT_WARN``
  (default 16) requests are in flight, with the age + path of the oldest.
"""

from __future__ import annotations

import logging
import logging.handlers
import os
from pathlib import Path
from typing import Any, Callable, Dict, Mapping, Optional, Sequence

from src import runtime_files
from src.request_health import BUDGETS, STATS

logger = logging.getLogger(__name__)
slow_logger = logging.getLogger("launcher.slowreq")

_SLOW_LOG_PATH = (
    Path(__file__).resolve().parent.parent.parent / "webapp" / "slow-requests.log"
)

_AUTOSTART_LOG_PATH = (
    Path(__file__).resolve().parent.parent.parent
    / "webapp"
    / "channel-autostart.log"
)

_DOORBELL_LOG_PATH = (
    Path(__file__).resolve().parent.parent.parent / "webapp" / "chief-doorbell.log"
)
_WORKTREE_SWEEP_LOG_PATH = (
    Path(__file__).resolve().parent.parent.parent / "webapp" / "worktree-sweep.log"
)

_SCHEDULER_LOG_PATH = (
    Path(__file__).resolve().parent.parent.parent / "webapp" / "jobs-scheduler.log"
)

_JOB_RUNNER_LOG_PATH = (
    Path(__file__).resolve().parent.parent.parent / "webapp" / "jobs-runner.log"
)

_WARNINGS_LOG_PATH = (
    Path(__file__).resolve().parent.parent.parent / "webapp" / "webapp-warnings.log"
)
# A WARNING flood (a wedge logs one per stalled request) must not fill the
# disk: 2 MB x 3 backups keeps days of normal history.
_WARNINGS_LOG_MAX_BYTES = 2 * 1024 * 1024
_WARNINGS_LOG_BACKUPS = 3

DEFAULT_SLOW_REQUEST_S = 3.0
# The SPA's boot legitimately fans out ~9 parallel fetches (observed in the
# e2e gate), so the floor sits well above that — a breadcrumb here must mean
# "abnormal", not "page loaded".
DEFAULT_INFLIGHT_WARN = 16


def ensure_file_log_handler(
    path: Path,
    *loggers: logging.Logger,
    fmt: str = "%(asctime)s [%(levelname)s] %(message)s",
) -> None:
    """Attach an INFO ``FileHandler`` at ``path`` to every logger in
    ``loggers``, exactly once each. Idempotent per logger — safe to call
    from ``create_app()`` on every boot. A logger with no file handler of its own has no
    lasting trail (``webapp-stderr.log`` keeps only two runs); this is the one place that attaches one for auth.log,
    slow-requests.log and channel-autostart.log."""
    resolved = path.resolve()
    pending = [
        lg
        for lg in loggers
        if not any(
            isinstance(h, logging.FileHandler)
            and Path(h.baseFilename).resolve() == resolved
            for h in lg.handlers
        )
    ]
    if not pending:
        return
    try:
        runtime_files.make_dirs(path.parent)
        fh = runtime_files.file_handler(path, mode="a", encoding="utf-8")
    except OSError as exc:
        logger.warning(f"⚠️  Could not open {path}: {exc}")
        return
    fh.setLevel(logging.INFO)
    fh.setFormatter(logging.Formatter(fmt))
    for lg in pending:
        lg.addHandler(fh)
        lg.setLevel(logging.INFO)


def ensure_slow_log_handler() -> None:
    """Attach the slow-requests.log file handler exactly once. Idempotent —
    safe to call from ``create_app()`` on every boot. Without a file handler
    the breadcrumbs would last only two runs in
    ``webapp-stderr.log``. INFO, so the hot polls' step timings land here too."""
    ensure_file_log_handler(_SLOW_LOG_PATH, slow_logger)


def ensure_autostart_log_handler(*targets: logging.Logger) -> None:
    """Send the Telegram autostart breadcrumbs to
    ``webapp/channel-autostart.log`` at INFO. Idempotent per logger —
    safe to call from ``create_app()`` on every boot. These
    loggers have no file handler of their own, so the "autostart is off" /
    per-profile started-or-skipped lines and the unreachable-session-host
    warning would otherwise sit only in the short-lived stderr log. The relay idle close's
    lines join them, for the same reason. Pass these channel loggers only,
    never the root: other modules' INFO stays out."""
    ensure_file_log_handler(
        _AUTOSTART_LOG_PATH, *targets,
        fmt="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )


def ensure_doorbell_log_handler(target: logging.Logger) -> None:
    """Send the chief doorbell's rings and skip reasons to
    ``webapp/chief-doorbell.log`` at INFO, for the same reason as the
    autostart log: under the tray's ``pythonw`` they would otherwise vanish."""
    ensure_file_log_handler(_DOORBELL_LOG_PATH, target)


def ensure_job_event_log_handler() -> None:
    """Persist every Job event published to the chief, or skipped with its
    reason, to ``webapp/chief-doorbell.log``, from the webapp's reaper and the
    executor alike. Task Scheduler starts the executor under ``pythonw``, where
    a line with no file handler vanishes."""
    ensure_file_log_handler(
        _DOORBELL_LOG_PATH,
        logging.getLogger("src.chief.events.job_failed"),
        logging.getLogger("src.chief.events.job_silent"),
    )


def ensure_worktree_sweep_log_handler(*targets: logging.Logger) -> None:
    """Persist every worktree the sweep removes or keeps to
    ``webapp/worktree-sweep.log``: a removed folder leaves no other trace, and
    under the tray's ``pythonw`` an INFO line with no file handler vanishes."""
    ensure_file_log_handler(_WORKTREE_SWEEP_LOG_PATH, *targets)


def ensure_scheduler_log_handler() -> None:
    """Persist every Task Scheduler entry created, replaced or removed to
    ``webapp/jobs-scheduler.log``, from the webapp's saves and the executor's
    one-shot cleanup alike. A lost entry shows only when its Job stops firing,
    so the line has to outlive the process and Windows' own event log."""
    ensure_file_log_handler(_SCHEDULER_LOG_PATH, logging.getLogger("src.jobs.schedule.schtasks"))


def ensure_job_runner_log_handler(target: logging.Logger) -> None:
    """Persist the executor's last line of each run to ``webapp/jobs-runner.log``:
    a runner still alive after it is stuck on the way out, and its console or
    ``pythonw`` keeps no record that it got that far."""
    ensure_file_log_handler(_JOB_RUNNER_LOG_PATH, target)


def ensure_warning_log_handler() -> None:
    """Persist every WARNING+ record the webapp logs to the rotating
    ``webapp/webapp-warnings.log``. Idempotent — safe to call from
    ``create_app()`` on every boot. The tray points the webapp's stderr at
    ``webapp-stderr.log``, which keeps only the current and the previous run,
    so a warning from a module with no file handler of its own (the server's
    errors included, since hypercorn's logger propagates) needs this longer trail. Attached to the
    root logger at WARNING only, leaving the root level untouched, so no
    module's INFO lands here."""
    root = logging.getLogger()
    resolved = _WARNINGS_LOG_PATH.resolve()
    if any(
        isinstance(h, logging.FileHandler)
        and Path(h.baseFilename).resolve() == resolved
        for h in root.handlers
    ):
        return
    try:
        _WARNINGS_LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
        fh = logging.handlers.RotatingFileHandler(
            _WARNINGS_LOG_PATH,
            maxBytes=_WARNINGS_LOG_MAX_BYTES,
            backupCount=_WARNINGS_LOG_BACKUPS,
            encoding="utf-8",
        )
    except OSError as exc:
        logger.warning(f"⚠️  Could not open {_WARNINGS_LOG_PATH}: {exc}")
        return
    fh.setLevel(logging.WARNING)
    fh.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s"))
    root.addHandler(fh)


def request_timing_options(
    get_budget_overrides: Optional[Callable[[], Optional[Mapping[str, Sequence[float]]]]] = None,
) -> Dict[str, Any]:
    """The launcher's arguments for the vendored ``RequestTimingMiddleware``.

    Its lines go to ``launcher.slowreq`` (so ``webapp/slow-requests.log``), the two
    thresholds come from the environment, and ``get_budget_overrides`` is read per
    request so a config edit applies live.
    """
    return {
        "classes": BUDGETS,
        "budget_overrides": get_budget_overrides,
        "slow_s": float(os.environ.get("LAUNCHER_SLOW_REQUEST_S", DEFAULT_SLOW_REQUEST_S)),
        "inflight_warn": int(os.environ.get("LAUNCHER_INFLIGHT_WARN", DEFAULT_INFLIGHT_WARN)),
        "stats": STATS,
        "log": slow_logger,
    }

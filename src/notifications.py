"""Failure notifications for Jobs-tab runs.

A small protocol surface + concrete Pushover/Telegram implementations;
the executor (:mod:`app.cli.commands.run_job_cmd`) calls
:func:`build_notifier_from_config` / :func:`build_telegram_notifier_from_config`
on finalisation and pushes when the run failed (or, optionally, when an
N-failure streak ticks over).

Three independent channels share this one finalisation hook (the third, the
chief mailbox event, lives in :mod:`src.chief.events.job_failed`):

* **Pushover (global)** — every job, gated by the master
  switch. Config keys live in :class:`src.webapp_config.WebappConfig`:

  * ``pushover_api_token`` / ``pushover_user_key`` — credentials.
    Missing creds → :class:`NoopNotifier`.
  * ``notify_on_failure`` — master switch (default off, so the feature
    ships dormant until the user opts in).
  * ``notify_failure_streak`` — extra fire when the consecutive-failure
    count equals this value (0 = disabled).
  * ``notify_failure_summary`` — when true, pipe the output tail through
    the local LLM hub (:mod:`src.hub_endpoint`, ``claude-haiku-4-5``)
    for a one-line "what went wrong" summary prepended to the push body.
    Hub unreachable → silently falls back to the raw tail.

* **Telegram (per-job)** — only jobs with
  ``Job.alert_on_failure = True``, via the vendored :mod:`src.notify`
  Telegram primitive. Config keys:

  * ``telegram_bot_token`` / ``telegram_chat_id`` — credentials.
    Missing creds → :class:`NoopNotifier`.
  * ``telegram_chat_log`` — optional second chat for routine
    log lines (the nightly zombie-cleanup summary), mirroring the fleet's
    ``attention`` / ``log`` split. Unset → the log category falls back to
    ``telegram_chat_id``, so a single-chat setup is unchanged.

  Opt-in per job (default off) so the shared Telegram chat isn't
  spammed by every job's failures.
"""

from __future__ import annotations

import logging
from datetime import datetime
from pathlib import Path
from typing import Any, List, NamedTuple, Optional, Protocol

import requests

from src import hub_endpoint, web_push
from src.chief.events.job_failed import publish_job_failed
from src.clients import llm as llm_client
from src.jobs.history.history import read_output_tail, read_run
from src.jobs.history.stats import consecutive_failed_runs
from src.jobs.run import pre_start
from src.jobs.run.adapter_job import job_runs_adapter
from src.jobs.run.outcome import OUTCOME_DEFERRED, OUTCOME_UNCONFIRMED, run_outcome
from src.jobs.run.run_status import RunStatus
from src.notify import NotifierError as TelegramNotifierError
from src.notify import TelegramNotifier

logger = logging.getLogger(__name__)

PUSHOVER_URL = "https://api.pushover.net/1/messages.json"

# Local LLM hub — see global CLAUDE.md "`local-llm-hub` local LLM hub".
# The model id lives once on :mod:`src.clients.llm`
# (:data:`llm_client.DEFAULT_MODEL`) — both hub callers route through the
# same client.
LOCAL_LLM_TIMEOUT_SECONDS = 8.0
SUMMARY_TAIL_CHARS = 500

# Root-cause-focused system prompt for the failure-tail summary — distinct
# from llm_client's driving-mode reply summary, but asked through the same
# hub client instead of a second hand-rolled one.
_FAILURE_SUMMARY_SYSTEM_PROMPT = (
    "You are reviewing the tail of a failed job's stdout/stderr. Reply with "
    "ONE sentence (<= 25 words) describing the most likely root cause. No "
    "preamble."
)
_FAILURE_SUMMARY_MAX_TOKENS = 120


class JobNotifier(Protocol):
    """Minimal push-notification surface — see :class:`PushoverNotifier`.

    Named to say which channel family it belongs to: this
    module's own Jobs-tab failure-alert protocol, distinct from the
    vendored, domain-free :class:`src.notify.Notifier` (single method
    ``send_text``, no ``severity``) that :class:`JobTelegramNotifier` below
    adapts to this shape.
    """

    def notify(self, title: str, body: str, severity: str) -> None: ...


class NoopNotifier:
    """No-op notifier — used when credentials are not configured."""

    def notify(self, title: str, body: str, severity: str) -> None:
        return None


class PushoverNotifier:
    """POST to Pushover. Errors are logged and swallowed.

    ``severity`` maps to Pushover ``priority``:

    * ``"info"``    →  -1 (low/no sound)
    * ``"warning"`` →   0 (normal)
    * ``"error"``   →   1 (high — bypass quiet hours)
    """

    _PRIORITY = {"info": -1, "warning": 0, "error": 1}

    def __init__(
        self,
        api_token: str,
        user_key: str,
        *,
        http: Any = None,
        timeout_seconds: float = 8.0,
    ) -> None:
        self._api_token = api_token
        self._user_key = user_key
        self._http = http or requests
        self._timeout_seconds = timeout_seconds

    def notify(self, title: str, body: str, severity: str = "warning") -> None:
        # Pushover caps message length at ~1024 chars; truncate so the
        # tail of long failures doesn't get dropped by Pushover itself.
        max_message = 1024
        message = body if len(body) <= max_message else body[: max_message - 1] + "…"
        payload = {
            "token": self._api_token,
            "user": self._user_key,
            "title": title[:250],
            "message": message,
            "priority": self._PRIORITY.get(severity, 0),
        }
        try:
            resp = self._http.post(
                PUSHOVER_URL, data=payload, timeout=self._timeout_seconds
            )
            if not (200 <= resp.status_code < 300):
                logger.warning(
                    f"⚠️  pushover non-2xx: rc={resp.status_code} "
                    f"body={resp.text[:200]!r}"
                )
        except Exception as exc:  # noqa: BLE001 — exec-side: never raise
            logger.warning(f"⚠️  pushover send failed: {exc}")


class JobTelegramNotifier:
    """Adapts the vendored :class:`src.notify.TelegramNotifier` to the
    :class:`JobNotifier` protocol used by the executor.

    ``title`` and ``body`` are joined into one plain-text message —
    Telegram has no separate subject line. Errors are logged and
    swallowed, same contract as :class:`PushoverNotifier`. Named distinctly
    from the vendored ``TelegramNotifier`` it wraps — the two
    classes have incompatible methods (``notify(title, body, severity)``
    here vs. ``send_text(text)`` there), and a shared name would force an
    import alias purely to avoid the collision.
    """

    def __init__(self, bot_token: str, chat_id: str) -> None:
        self._notifier = TelegramNotifier(bot_token, chat_id)

    def notify(self, title: str, body: str, severity: str = "warning") -> None:
        try:
            self._notifier.send_text(f"{title}\n\n{body}" if body else title)
        except TelegramNotifierError as exc:
            logger.warning(f"⚠️  telegram send failed: {exc}")


def summarise_failure(
    tail: str, *, base_url: Optional[str] = None
) -> Optional[str]:
    """Ask the local LLM hub for a one-line summary of ``tail``.

    Routes through the shared :func:`src.clients.llm.summarize` hub client
    instead of hand-rolling a second one — same OpenAI-shape
    ``/v1/chat/completions`` call, model constant, and ``LlmError`` handling
    as the Coding-tab read-aloud summary, just with a root-cause-focused
    system prompt, a short (executor-safe) timeout, and a capped reply.

    ``base_url`` is the saved hub address (``WebappConfig.llm_hub_url``);
    with none, :func:`src.hub_endpoint.resolve` says where the hub is. The
    summary has its own switch (``notify_failure_summary``), so Local hub being
    off does not stop it.

    Returns ``None`` when the address cannot be read, the hub is unreachable or
    the response is malformed — the caller falls back to the raw tail. Bounded by a
    short timeout so a wedged hub can't stall the executor's exit.
    """
    snippet = tail[-SUMMARY_TAIL_CHARS:] if tail else ""
    if not snippet.strip():
        return None
    hub = hub_endpoint.resolve(base_url)
    if not hub.url:
        logger.warning(f"⚠️  failure summary skipped, hub address unknown: {hub.reason}")
        return None
    try:
        summary = llm_client.summarize(
            hub.url,
            snippet,
            feature="failure-summary",
            system_prompt=_FAILURE_SUMMARY_SYSTEM_PROMPT,
            max_tokens=_FAILURE_SUMMARY_MAX_TOKENS,
            timeout=LOCAL_LLM_TIMEOUT_SECONDS,
        )
    except llm_client.LlmError as exc:
        logger.debug(f"local LLM summary skipped: {exc}")
        return None
    return summary.splitlines()[0].strip() or None


def build_notifier_from_config(cfg: Any) -> JobNotifier:
    """Construct a JobNotifier from a :class:`WebappConfig`-shaped object.

    Returns :class:`NoopNotifier` when creds or the master switch are
    missing — every caller can unconditionally ``notifier.notify(...)``.
    """
    api_token = getattr(cfg, "pushover_api_token", "") or ""
    user_key = getattr(cfg, "pushover_user_key", "") or ""
    if not (api_token and user_key):
        return NoopNotifier()
    return PushoverNotifier(api_token, user_key)


TELEGRAM_CATEGORY_LOG = "log"


def build_telegram_notifier_from_config(
    cfg: Any, *, category: Optional[str] = None
) -> JobNotifier:
    """Construct a Telegram :class:`JobNotifier` from a :class:`WebappConfig`-shaped object.

    Returns :class:`NoopNotifier` when either credential is missing —
    every caller can unconditionally ``notifier.notify(...)``.

    ``category`` picks the chat the way fleet-config's
    ``resolve_notify_target`` does: :data:`TELEGRAM_CATEGORY_LOG` tries
    ``cfg.telegram_chat_log`` first and **falls back to** ``telegram_chat_id``
    when it is unset. No category (failure alerts) always uses
    ``telegram_chat_id`` — the alerts chat.
    """
    bot_token = getattr(cfg, "telegram_bot_token", "") or ""
    chat_id = ""
    if category == TELEGRAM_CATEGORY_LOG:
        chat_id = getattr(cfg, "telegram_chat_log", "") or ""
    chat_id = chat_id or getattr(cfg, "telegram_chat_id", "") or ""
    if not (bot_token and chat_id):
        return NoopNotifier()
    return JobTelegramNotifier(bot_token, chat_id)


def notify_failure(
    cfg: Any,
    job: Any,
    run_dir: Path,
    *,
    status: str,
    exit_code: Optional[int],
    reaped: bool = False,
    watchdog_note: Optional[str] = None,
    notifier: Optional[JobNotifier] = None,
    telegram_notifier: Optional[JobNotifier] = None,
) -> None:
    """Push failure notifications for a ``failed`` finalisation.

    Shared by the executor's normal finalise
    (:func:`app.cli.commands.run_job_cmd._finalize_run`) and the stranded-run
    reconciler (:func:`src.jobs.run.reap._reap_one`) — a run that
    fails because the launcher discovered a dead executor pages the same way
    a run that fails on its own exit code does.

    Four independent channels, all no-op on success:

    * Chief mailbox — one ``job-failed`` event for the fleet chief,
      gated by ``cfg.chief_job_failures``, a live chief and the canonical
      instance (:func:`src.chief.events.job_failed.publish_job_failed`).
    * Web push — each subscribed device's own switch (:func:`_push_to_devices`).
    * Pushover (global) — gated by ``cfg.notify_on_failure``, every job.
    * Telegram (per-job) — gated by ``job.alert_on_failure``,
      fires only for jobs that opted in.

    Either resolving to :class:`NoopNotifier` (no creds) is a silent
    no-op for that channel. The optional LLM summary (Pushover only) is
    best-effort; hub down → raw tail only. Any error inside this path is
    logged and swallowed — finalisation must keep going.

    ``exit_code`` is ``None`` for a reaped run — the dead executor never
    reported one — and renders as ``exit=unknown`` rather than a
    fabricated number; ``reaped=True`` appends a short note so the
    recipient knows this failure was discovered late, not live.

    ``watchdog_note`` is the executor's own
    :attr:`~app.cli.commands.run_job_supervision.RunWatchdog.note` — e.g.
    ``"watchdog: max runtime 33min exceeded"`` — passed through by the
    caller that already stamped it into the run record, rather than
    re-read from the just-written ``run.json`` here. A bare exit code
    from a watchdog kill is otherwise indistinguishable from the job's own
    failure and actively misleading (the process was healthy, just slow).
    Composes with ``reaped`` if a future caller ever has both.

    **Not every ``failed`` finalisation is reported as a failure.**
    Both channels consult :func:`src.jobs.run.outcome.run_outcome`: an exit
    code meaning "delivery was never established" pages as ``❓ … not
    confirmed`` at ``warning`` severity (Pushover priority 0 — no quiet-hour
    bypass) instead of ``❌ … failed`` at ``error``, and both bodies name the
    exit code's own meaning so the recipient need not open the log to learn
    that 124 is a stall. A run this launcher killed, reaped or watchdogged is
    a failure regardless of the code the torn-down tree reported. An exit code
    the job itself declares ``deferred`` sends nothing at all.

    A run that failed before it started (its record carries a
    :mod:`src.jobs.run.pre_start` reason class) has no exit code of its own: it
    renders ``exit=-`` with the class, and alerts once per failure streak.
    """
    try:
        if status != RunStatus.FAILED:
            return
        reason = pre_start.reason_of(read_run(run_dir))
        if reason is not None:
            _notify_pre_start(cfg, job, run_dir, reason, reaped, notifier, telegram_notifier)
            return
        wording = _failure_wording(job, run_dir, status, exit_code, reaped, watchdog_note)
        if wording is None:
            return

        # Independent of the channels below: its own switch and swallow, so no
        # push credential or push error can keep the chief from hearing of it.
        publish_job_failed(
            cfg, job, run_dir,
            exit_code=exit_code,
            outcome="not-confirmed" if wording.unconfirmed else "failed",
        )
        _alert_owner(cfg, job, run_dir, wording, notifier, telegram_notifier)
    except Exception as exc:  # noqa: BLE001 — never block finalisation
        logger.warning(f"⚠️  notification path raised: {exc}")


def _notify_pre_start(
    cfg: Any, job: Any, run_dir: Path, reason: str, reaped: bool,
    notifier: Optional[JobNotifier], telegram_notifier: Optional[JobNotifier],
) -> None:
    """Alert the chief and the owner of a run that never started, each once per streak."""
    told = pre_start.told_in_streak(job.id, run_dir.name)
    published = publish_job_failed(
        cfg, job, run_dir, exit_code=None, outcome=reason, already_told=told.chief,
    )
    # Before the sends: a channel that breaks must not turn every repeat into a new alert.
    pre_start.mark_told(
        run_dir, pre_start.Told(owner=True, chief=told.chief or published is not None)
    )
    late = " (reaped — end time not confirmed)" if reaped else ""
    wording = _FailureWording(
        unconfirmed=False, mark="❌", verdict="failed", severity="error", exit_text="-",
        detail=f"run={run_dir.name} exit=-{late} — did not start: {reason}",
    )
    if not told.owner:
        _alert_owner(cfg, job, run_dir, wording, notifier, telegram_notifier)
    elif cfg.notify_on_failure:
        _push_streak(cfg, job, run_dir, notifier or build_notifier_from_config(cfg), wording)


def _alert_owner(
    cfg: Any, job: Any, run_dir: Path, wording: "_FailureWording",
    notifier: Optional[JobNotifier], telegram_notifier: Optional[JobNotifier],
) -> None:
    """The owner's own channels: web push, Pushover and the per-job Telegram alert."""
    _push_to_devices(job, run_dir, wording)

    if cfg.notify_on_failure:
        _push_failure(cfg, job, run_dir, notifier or build_notifier_from_config(cfg), wording)

    if job.alert_on_failure:
        telegram_notifier = telegram_notifier or build_telegram_notifier_from_config(cfg)
        if not isinstance(telegram_notifier, NoopNotifier):
            when = datetime.now().strftime("%Y-%m-%d %H:%M")
            telegram_notifier.notify(
                f"{wording.mark} {job.name} {wording.verdict}",
                f"{when} — {wording.detail}",
                severity=wording.severity,
            )


def _push_to_devices(job: Any, run_dir: Path, wording: "_FailureWording") -> None:
    """The Board app's web push: one per run, to each device with Job or pipeline
    failed on, sent only by the canonical instance (:func:`src.web_push.notify`)."""
    web_push.notify(
        web_push.KIND_FAILED, f"job:{job.id}:{run_dir.name}",
        f"Board: {job.name} {wording.verdict}", wording.detail, "/?board=other",
    )


class _FailureWording(NamedTuple):
    """How one failed finalisation is worded on every channel."""

    unconfirmed: bool
    mark: str
    verdict: str
    severity: str
    exit_text: str
    detail: str     # "run=<id> exit=<code>" plus the origin and reason notes


def _failure_wording(
    job: Any, run_dir: Path, status: str, exit_code: Optional[int], reaped: bool,
    watchdog_note: Optional[str],
) -> Optional[_FailureWording]:
    """The alert wording for a ``failed`` run, or ``None`` when its job
    declared the exit code a deferral and nothing is sent."""
    exit_text = "unknown" if exit_code is None else str(exit_code)
    origin_note = " (reaped — end time not confirmed)" if reaped else ""
    if watchdog_note:
        origin_note += f" ({watchdog_note})"

    # A run this launcher itself ended or found dead is a failure whatever
    # exit code the torn-down tree reported; otherwise the scheduled-run
    # adapter's exit code decides whether this alert may use the word
    # "failed" at all. An unconfirmed run still pages —
    # nobody established that it delivered — but calling it a failure is
    # exactly what made these alerts stop being read.
    outcome, outcome_reason = run_outcome({
        "status": status,
        "exit_code": exit_code,
        "reaped": reaped,
        "watchdog": bool(watchdog_note),
    }, job.exit_outcomes, adapter_run=job_runs_adapter(job))
    if outcome == OUTCOME_DEFERRED:
        # The job declared this exit code a designed deferral: the
        # child chose not to do the work, and paging about it every night
        # is what trains a reader to ignore the real failures.
        logger.info(
            f"ℹ️ {job.id} run {run_dir.name} deferred (exit {exit_text}); "
            f"no failure alert"
        )
        return None
    unconfirmed = outcome == OUTCOME_UNCONFIRMED
    reason_note = f" — {outcome_reason}" if outcome_reason else ""
    return _FailureWording(
        unconfirmed=unconfirmed,
        mark="❓" if unconfirmed else "❌",
        verdict="not confirmed" if unconfirmed else "failed",
        severity="warning" if unconfirmed else "error",
        exit_text=exit_text,
        detail=f"run={run_dir.name} exit={exit_text}{origin_note}{reason_note}",
    )


def _push_failure(cfg: Any, job: Any, run_dir: Path, notifier: JobNotifier, wording: _FailureWording) -> None:
    """The Pushover failure alert, plus the streak alert when it is reached."""
    if isinstance(notifier, NoopNotifier):
        return
    tail = read_output_tail(run_dir, max_bytes=8 * 1024)
    body_parts: List[str] = []
    if cfg.notify_failure_summary:
        # With the hub switched off the saved address is not used either.
        saved = cfg.llm_hub_url if getattr(cfg, "llm_hub_enabled", True) else ""
        summary = summarise_failure(tail, base_url=saved)
        if summary:
            body_parts.append(summary)
    # The raw tail is what an operator wants when the summary is
    # missing or wrong — always include the last 500 chars.
    body_parts.append(tail[-500:] if tail else "(no output captured)")
    body_parts.append(f"— job={job.id} {wording.detail}")
    # The failed title is unchanged — "❌ <job>" already said it.
    # Only the new state needs the word, because ❓ alone is not
    # self-explanatory the way ❌ is.
    title = f"{wording.mark} {job.name}" + (
        f" — {wording.verdict}" if wording.unconfirmed else ""
    )
    notifier.notify(title, "\n\n".join(body_parts), severity=wording.severity)
    _push_streak(cfg, job, run_dir, notifier, wording)


def _push_streak(cfg: Any, job: Any, run_dir: Path, notifier: JobNotifier, wording: _FailureWording) -> None:
    """The one Pushover alert for reaching the configured failure count."""
    if isinstance(notifier, NoopNotifier):
        return
    streak = cfg.notify_failure_streak
    if streak and streak > 1:
        count = consecutive_failed_runs(job.id)
        if count == streak:
            notifier.notify(
                f"🔁 {job.name} — {count} consecutive failures",
                f"Failure streak reached {count} runs.\n"
                f"Most recent: {run_dir.name} (exit {wording.exit_text}).",
                severity="error",
            )

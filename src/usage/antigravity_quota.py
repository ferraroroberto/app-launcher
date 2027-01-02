"""Antigravity's limits for the usage card, read from ``agy usage``.

``agy usage --output-format json`` reports two model groups (Gemini, and
Claude-and-GPT), each with a weekly and a five-hour bucket that carries the
*remaining* fraction and its reset time. The usage meter draws *used*
percentages, so each bucket is converted once here.

The CLI spawn takes a couple of seconds, so a sweep runs on a background
thread at most every :data:`AGY_USAGE_TTL_SECONDS` and the 5 s poll reads the
last result (the same shape as Grok's spend row in :mod:`src.usage.quota`).
A reading that cannot be established is its own ``unknown`` state, never 0 or
100 percent. The same holds for one window: a window already running that
reports nothing used has no percentage, and says why.
"""

from __future__ import annotations

import json
import logging
import shutil
import subprocess
import time
from datetime import datetime, timedelta, timezone
from threading import Lock, Thread
from typing import Any, Callable, Dict, Optional

from src.env_path import effective_path
from src.subprocess_flags import NO_WINDOW

logger = logging.getLogger(__name__)

# The limits move on a five-hour and a weekly scale; a few minutes keeps the
# card current without a CLI spawn on every poll.
AGY_USAGE_TTL_SECONDS = 300.0
AGY_USAGE_TIMEOUT_SECONDS = 20
# A sweep that fails keeps the last good reading, dimmed, for this long; after
# that its resets and numbers may be wrong, so the row says unknown.
AGY_STALE_AFTER_SECONDS = 3600.0

# A bucket's own ``window`` -> (row key, duration in minutes).
_WINDOWS = {"5h": ("five_hour", 300), "weekly": ("weekly", 10080)}
# The Gemini group is the row's headline: it is what a Neon lane spends.
_GEMINI_GROUP_PREFIX = "gemini"
# An unused window resets a full window from the moment it is asked; this much
# clock skew and CLI run time still counts as unused.
_UNUSED_RESET_SLACK = timedelta(seconds=120)

_cache_lock = Lock()
_cache: Dict[str, Any] = {}


def _reset_instant(text: Any) -> Optional[str]:
    """The reset time as the CLI wrote it, or ``None`` for an unusable one.

    A window nobody has used yet reports the Unix epoch; showing a reset in
    1970 would be a lie, so it reads as no reset time."""
    if not isinstance(text, str):
        return None
    try:
        stamp = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if stamp.tzinfo is None or stamp.year <= 1970:
        return None
    return text


def _is_running(resets_at: Optional[str], minutes: int, now: datetime) -> bool:
    """Whether the window started before this reading, going by its reset."""
    if resets_at is None:
        return False
    reset = datetime.fromisoformat(resets_at.replace("Z", "+00:00"))
    return reset - now < timedelta(minutes=minutes) - _UNUSED_RESET_SLACK


def _bucket_window(bucket: Dict[str, Any], now: datetime) -> Optional[Dict[str, Any]]:
    spec = _WINDOWS.get(str(bucket.get("window") or ""))
    remaining = bucket.get("remaining_fraction")
    if spec is None or isinstance(remaining, bool) or not isinstance(remaining, (int, float)):
        return None
    if not 0.0 <= remaining <= 1.0:
        return None
    window: Dict[str, Any] = {
        "key": spec[0],
        "used_percentage": 0.0,
        "resets_at": _reset_instant(bucket.get("reset_time")),
        "duration_minutes": spec[1],
    }
    if remaining < 1.0:
        # Any use at all reads as use: rounding must not turn it into 0%.
        window["used_percentage"] = max(round((1.0 - float(remaining)) * 100.0, 1), 0.1)
    elif _is_running(window["resets_at"], spec[1], now):
        window["used_percentage"] = None
        window["reason"] = "running_window_reports_no_use"
    return window


def parse_agy_usage(
    stdout: str, *, now: Optional[datetime] = None
) -> Optional[Dict[str, Any]]:
    """The two groups' windows from ``agy usage --output-format json``.

    Returns ``{"gemini": {...}, "other": {...}}`` where each side maps
    ``five_hour`` / ``weekly`` to a window or ``None``; ``None`` when the
    output is not the documented shape or carries no Gemini window at all
    (nothing to headline, so the row must say unknown)."""
    try:
        data = json.loads(stdout)
    except ValueError:
        return None
    if not isinstance(data, dict) or data.get("status") != "SUCCESS":
        return None
    command = data.get("command")
    body = command.get("data") if isinstance(command, dict) else None
    groups = body.get("groups") if isinstance(body, dict) else None
    if not isinstance(groups, list):
        return None
    asked_at = now or datetime.now(timezone.utc)
    parsed: Dict[str, Dict[str, Any]] = {
        "gemini": {"five_hour": None, "weekly": None},
        "other": {"five_hour": None, "weekly": None},
    }
    for group in groups:
        if not isinstance(group, dict):
            continue
        name = str(group.get("name") or "").lower()
        side = "gemini" if name.startswith(_GEMINI_GROUP_PREFIX) else "other"
        for bucket in group.get("buckets") or []:
            window = _bucket_window(bucket, asked_at) if isinstance(bucket, dict) else None
            if window is not None:
                parsed[side][window.pop("key")] = window
    if parsed["gemini"]["five_hour"] is None and parsed["gemini"]["weekly"] is None:
        return None
    return parsed


def _run_agy_usage(exe: str) -> Optional[str]:
    """The CLI's stdout, or ``None`` when it failed or timed out."""
    try:
        result = subprocess.run(
            [exe, "usage", "--output-format", "json"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=AGY_USAGE_TIMEOUT_SECONDS,
            creationflags=NO_WINDOW,
        )
    except (OSError, subprocess.SubprocessError):
        logger.info("ℹ️ agy usage: process failed")
        return None
    if result.returncode != 0:
        logger.info("ℹ️ agy usage: exit %s", result.returncode)
        return None
    return result.stdout


def _line(
    state: str,
    reason: str,
    parsed: Optional[Dict[str, Any]],
    updated_at: Optional[str],
) -> Dict[str, Any]:
    gemini = (parsed or {}).get("gemini") or {}
    other = (parsed or {}).get("other") or {}
    return {
        "harness": "antigravity",
        "provider": "google",
        "label": "Antigravity",
        "state": state,
        "reason": reason,
        "stale": state == "stale",
        "updated_at": updated_at,
        "five_hour": gemini.get("five_hour"),
        "weekly": gemini.get("weekly"),
        # The Claude-and-GPT group shares the account but not the budget.
        "claude_gpt": {"five_hour": other.get("five_hour"), "weekly": other.get("weekly")},
    }


def read_agy_line(
    exe: Optional[str],
    *,
    now: Optional[datetime] = None,
    runner: Callable[[str], Optional[str]] = _run_agy_usage,
    previous: Optional[Dict[str, Any]] = None,
    previous_age_seconds: Optional[float] = None,
) -> Dict[str, Any]:
    """One sweep: the row for what ``agy usage`` says now.

    ``unsupported`` when the CLI is absent; ``unknown`` when it fails or
    prints something unparseable and there is no recent good reading to keep;
    ``stale`` (the last good numbers, dimmed) when it fails within
    :data:`AGY_STALE_AFTER_SECONDS` of a good one.
    """
    stamp = (now or datetime.now(timezone.utc)).isoformat()
    if not exe:
        return _line("unsupported", "agy_not_installed", None, stamp)
    output = runner(exe)
    parsed = parse_agy_usage(output, now=now) if output is not None else None
    if parsed is not None:
        return _line("available", "agy_usage", parsed, stamp)
    reason = "agy_usage_unreadable"
    keep = (
        previous is not None
        and previous.get("state") in ("available", "stale")
        and previous_age_seconds is not None
        and previous_age_seconds < AGY_STALE_AFTER_SECONDS
    )
    if keep:
        return {**previous, "state": "stale", "reason": reason, "stale": True}
    return _line("unknown", reason, None, stamp)


def _sweep() -> None:
    with _cache_lock:
        previous = _cache.get("line")
        good_at = _cache.get("good_at")
    age = None if good_at is None else time.monotonic() - good_at
    try:
        exe = shutil.which("agy", path=effective_path())
        line = read_agy_line(exe, previous=previous, previous_age_seconds=age)
    except Exception:  # noqa: BLE001 - a failed sweep must still clear in_flight
        logger.exception("❌ agy usage sweep failed")
        line = _line("unknown", "agy_usage_unreadable", None, None)
    with _cache_lock:
        _cache.update(line=line, at=time.monotonic(), in_flight=False)
        if line["state"] == "available":
            _cache["good_at"] = _cache["at"]


def antigravity_quota_line(
    *,
    now: Optional[float] = None,
    start: Optional[Callable[[Callable[[], None]], None]] = None,
) -> Dict[str, Any]:
    """Antigravity's usage row from the last sweep (``unknown`` until one lands).

    A sweep starts on a background thread when the last one is older than
    :data:`AGY_USAGE_TTL_SECONDS` and none is running, so a poll never waits
    on the CLI."""
    tick = time.monotonic() if now is None else now
    with _cache_lock:
        cached = _cache.get("line")
        fresh = cached is not None and tick - _cache["at"] < AGY_USAGE_TTL_SECONDS
        launch = not fresh and not _cache.get("in_flight")
        if launch:
            _cache["in_flight"] = True
    if launch:
        (start or (lambda fn: Thread(target=fn, daemon=True).start()))(_sweep)
    if cached is None:
        return _line("unknown", "agy_usage_pending", None, None)
    return dict(cached)

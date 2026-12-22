"""What every part of the launcher logged in the last N minutes, as one text.

Reads the tail of each ``*.log`` in ``webapp/`` (and its rolled ``.log.N``),
keeps the dated lines inside the window, tags each with its file and merges
them in time order. An undated line (a traceback) stays with the line above it.
Per-session logs live in a subfolder and are never read: they hold what the
owner typed. Configured secrets and credentials in URLs or headers are blanked.
The kept forced restarts lead the text, whatever the window, each with the
evidence behind its likely cause.
"""

from __future__ import annotations

import logging
import os
import re
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, List, Optional, Tuple

from src.monitoring import failure_evidence, heal_incidents

logger = logging.getLogger(__name__)

LOG_DIR = Path(__file__).resolve().parents[2] / "webapp"
WINDOWS_MINUTES = (15, 60, 180)
# Covers the longest window of the busiest log without loading its whole history.
_TAIL_BYTES = 4 * 1024 * 1024
# The gate's own output, not this app's.
_SKIPPED_PREFIXES = ("e2e-", "verify-progress")

_LOG_NAME = re.compile(r"^(.+)\.log(?:\.\d+)?$")
_STAMP = re.compile(r"^\[?(\d{4}-\d\d-\d\d)[ T](\d\d:\d\d:\d\d)")
_CREDENTIAL = re.compile(
    r"(?i)(\b(?:bearer|basic)\s+|[?&](?:tt|token|access_token|key|code|password|ticket)=)[^&\s\"'#]{4,}"
)
_SECRET_FIELDS = (
    "auth_token", "auth_password", "pushover_api_token", "pushover_user_key", "telegram_bot_token",
)
# Blanking a shorter value would hit unrelated words all over the text.
_MIN_SECRET = 6

Record = Tuple[datetime, str, List[str]]


def configured_secrets(cfg: Any) -> List[str]:
    """Every secret the webapp config holds, longest first."""
    values = [getattr(cfg, name, "") for name in _SECRET_FIELDS]
    values.extend((getattr(cfg, "secrets", None) or {}).values())
    kept = {v for v in values if isinstance(v, str) and len(v) >= _MIN_SECRET}
    return sorted(kept, key=len, reverse=True)


def redact(text: str, secrets: List[str]) -> str:
    """``text`` with ``secrets`` and any credential in a URL or header blanked."""
    for secret in secrets:
        text = text.replace(secret, "[redacted]")
    return _CREDENTIAL.sub(r"\1[redacted]", text)


def _incident_lines() -> List[str]:
    """The kept forced restarts, newest first, each with the evidence behind its cause."""
    try:
        incidents = heal_incidents.load()
    except heal_incidents.UnreadableStore as exc:
        return [f"not read: {exc}"]
    out: List[str] = []
    for row in incidents:
        out.append(f"{row.at}: {row.cause_text}")
        out.append(
            f"  {row.outcome}; {row.trigger}; {row.failed_probes} failed checks, health={row.health}; "
            f"stopped pid {row.pid_stopped or 'none'}, started pid {row.pid_started or 'none'}")
        if row.error:
            out.append(f"  error: {row.error}")
        if row.still:
            out.append(f"  after the forced restart, still failing: {row.still}")
        for moment, seen in row.evidence.items():
            out.append(f"  {moment} ({seen.get('at') or 'time unknown'}):")
            out.extend(f"    {line}" for line in failure_evidence.lines(seen))
    return out or ["none recorded"]


def tail(path: Path, max_bytes: int = _TAIL_BYTES) -> List[str]:
    """The whole lines in the last ``max_bytes`` of ``path``. Raises ``OSError``."""
    with open(path, "rb") as fh:
        start = max(0, fh.seek(0, os.SEEK_END) - max_bytes)
        fh.seek(start)
        lines = fh.read(max_bytes).decode("utf-8", errors="replace").splitlines()
    return lines[1:] if start else lines


def line_time(line: str) -> Optional[datetime]:
    """When a log line was written, this PC's time; ``None`` for an undated one."""
    match = _STAMP.match(line)
    return datetime.fromisoformat(f"{match[1]}T{match[2]}") if match else None


def _records(path: Path, source: str, start: datetime, end: datetime) -> List[Record]:
    records: List[Record] = []
    current: Optional[List[str]] = None
    for line in tail(path):
        if at := line_time(line):
            current = [line] if start <= at <= end else None
            if current is not None:
                records.append((at, source, current))
        elif current is not None and line.strip():
            current.append(line)
    return records


def build(cfg: Any, minutes: int, *, now: Optional[datetime] = None) -> str:
    """The window's text; a log that could not be read is named, never left out silently."""
    end = now or datetime.now()
    start = (end - timedelta(minutes=minutes)).replace(microsecond=0)
    records: List[Record] = []
    unreadable: List[str] = []
    for path in sorted(LOG_DIR.iterdir()):
        match = _LOG_NAME.match(path.name)
        if match is None or path.name.startswith(_SKIPPED_PREFIXES):
            continue
        try:
            if path.is_file() and datetime.fromtimestamp(path.stat().st_mtime) >= start:
                records.extend(_records(path, match[1], start, end))
        except (OSError, ValueError) as exc:
            logger.warning(f"⚠️ diagnostics: {path.name} not read: {exc}")
            unreadable.append(f"{path.name} ({type(exc).__name__})")
    records.sort(key=lambda record: record[0])
    head = [
        "app-launcher diagnostics",
        f"window: last {minutes} minutes, {start:%Y-%m-%d %H:%M:%S} to {end:%H:%M:%S} (this PC's time)",
        f"records: {len(records)}",
    ]
    if unreadable:
        head.append(f"not read: {', '.join(unreadable)}")
    body = ["\n    ".join([f"[{source}] {lines[0]}", *lines[1:]]) for _at, source, lines in records]
    text = "\n".join([
        *head, "", "== Forced webapp restarts, newest first", *_incident_lines(),
        "", "== Logs, oldest first", *body]) + "\n"
    return redact(text, configured_secrets(cfg))

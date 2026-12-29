"""One JSON line per voice connector call or refusal, with the full exchange.

Each line holds the time, the usage surface (``voice-connector``) with the
call's ``start`` and ``end``, the vendor (from the path), the tool, the action it
carried out (a ``confirm_action`` runs a held stop or dispatch), the verdict
(``delivered``, ``queued``, ``not-armed``, ``refused:secret``...), the
duration in milliseconds, the length of any text argument and the target
session's short id (``-`` where a field does not apply), then ``request``,
the tool's arguments as the assistant sent them, and ``response``, what the
assistant got back: the answer, or the error sentence. A message sent by
voice and a session's reply read back are both in it, so any call can be
audited later. A Telegram message's text is the exception: only its chat and
length are kept.

The file stays on this PC (``webapp/`` is gitignored) and keeps
``retention_days`` of calls: older lines are dropped when the connector
starts and then at most once an hour. Settings reads only the summary fields
(:func:`summary`), never the text.
"""

from __future__ import annotations

import datetime
import json
import logging
import os
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from src import runtime_files
from src.voice_connector.standing.config import LOG_RETENTION_DEFAULT_DAYS

logger = logging.getLogger(__name__)

# A line with a full reply can run to several kilobytes, so the tail read for
# the 20 lines Settings shows is sized for that, and still never the whole of
# a long-lived log.
_TAIL_BYTES = 1024 * 1024
# How often a long-running connector drops lines past the retention.
_PRUNE_EVERY_S = 3600.0

PROJECT_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_LOG_PATH = PROJECT_ROOT / "webapp" / "voice-connector.log"

#: Written where a field does not apply, such as the tool of a refused request.
NONE = "-"
#: The usage surface every line belongs to, beside the launcher's Screen time.
SURFACE = "voice-connector"

#: The fields Settings shows; ``request`` and ``response`` stay in the file.
SUMMARY_FIELDS = ("time", "vendor", "tool", "action", "verdict", "duration_ms", "text_length", "session")


def summary(entry: Dict[str, Any]) -> Dict[str, Any]:
    """One logged call without its text."""
    return {k: entry[k] for k in SUMMARY_FIELDS if k in entry}


def _time_of(raw: str) -> Optional[datetime.datetime]:
    try:
        stamp = json.loads(raw).get("time")
        return datetime.datetime.fromisoformat(stamp) if isinstance(stamp, str) else None
    except (ValueError, AttributeError):
        return None


class CallLog:
    """Appends call lines to one file; safe to share across threads."""

    def __init__(self, path: Path = DEFAULT_LOG_PATH, *, retention_days: int = LOG_RETENTION_DEFAULT_DAYS,
                 clock=time.monotonic) -> None:
        self._path = Path(path)
        self._lock = threading.Lock()
        self._retention_days = retention_days
        self._clock = clock
        self._pruned_at: Optional[float] = None

    @property
    def path(self) -> Path:
        return self._path

    @property
    def retention_days(self) -> int:
        return self._retention_days

    def record(
        self,
        *,
        vendor: str,
        tool: str,
        verdict: str,
        duration_ms: float,
        text_length: int = 0,
        session: str = "",
        action: str = "",
        request: Optional[Dict[str, Any]] = None,
        response: Any = None,
    ) -> None:
        """Append one line. A write failure is logged, never raised: the call
        it describes has already been answered."""
        end = datetime.datetime.now().astimezone()
        start = end - datetime.timedelta(milliseconds=max(0.0, duration_ms))
        line = json.dumps(
            {
                "time": end.isoformat(timespec="seconds"),
                # The usage surface (src/usage/voice_time.py) reads start and
                # end; ``time`` alone is whole seconds.
                "surface": SURFACE,
                "start": start.isoformat(timespec="milliseconds"),
                "end": end.isoformat(timespec="milliseconds"),
                "vendor": vendor or NONE,
                "tool": tool or NONE,
                "action": action or NONE,
                "verdict": verdict,
                "duration_ms": round(duration_ms, 1),
                "text_length": int(text_length),
                "session": session or NONE,
                "request": request or {},
                "response": response,
            },
            ensure_ascii=False,
            default=str,
        )
        try:
            with self._lock:
                self._prune_if_due()
                runtime_files.make_dirs(self._path.parent)
                with runtime_files.open_for_write(self._path, "a", encoding="utf-8") as handle:
                    handle.write(line + "\n")
        except OSError as exc:
            logger.warning(f"⚠️ voice connector: could not write the call log {self._path}: {exc}")

    def _prune_if_due(self) -> None:
        if self._pruned_at is not None and self._clock() - self._pruned_at < _PRUNE_EVERY_S:
            return
        self.prune()

    def prune(self, now: Optional[datetime.datetime] = None) -> int:
        """Drop the lines older than the retention; how many were dropped. A
        line whose time cannot be read is kept: it is not known to be old."""
        self._pruned_at = self._clock()
        current = now or datetime.datetime.now().astimezone()
        cutoff = current - datetime.timedelta(days=self._retention_days)
        try:
            with open(self._path, encoding="utf-8", errors="replace") as handle:
                lines = handle.read().splitlines()
        except FileNotFoundError:
            return 0
        except OSError as exc:
            logger.warning(f"⚠️ voice connector: could not read the call log to prune it: {exc}")
            return 0
        kept = [raw for raw in lines if (stamp := _time_of(raw)) is None or stamp >= cutoff]
        dropped = len(lines) - len(kept)
        if not dropped:
            return 0
        partial = self._path.with_suffix(self._path.suffix + ".tmp")
        try:
            with runtime_files.open_for_write(partial, "w", encoding="utf-8") as handle:
                handle.write("".join(raw + "\n" for raw in kept))
            runtime_files.replace(partial, self._path)
        except OSError as exc:
            logger.warning(f"⚠️ voice connector: could not prune the call log: {exc}")
            return 0
        logger.info(f"ℹ️ voice connector: dropped {dropped} call log lines older than {self._retention_days} days")
        return dropped

    def recent(self, limit: int = 20) -> Optional[List[Dict[str, Any]]]:
        """The newest ``limit`` lines, newest first; ``[]`` before the first
        call, ``None`` when the file cannot be read."""
        try:
            with open(self._path, "rb") as handle:
                handle.seek(0, os.SEEK_END)
                size = handle.tell()
                handle.seek(max(0, size - _TAIL_BYTES))
                chunk = handle.read().decode("utf-8", errors="replace")
        except FileNotFoundError:
            return []
        except OSError as exc:
            logger.warning(f"⚠️ voice connector: could not read the call log {self._path}: {exc}")
            return None
        lines: List[Dict[str, Any]] = []
        # The first line of a chunk that did not start at 0 may be cut.
        for raw in reversed(chunk.splitlines()[1:] if size > _TAIL_BYTES else chunk.splitlines()):
            try:
                entry = json.loads(raw)
            except ValueError:
                continue
            if isinstance(entry, dict):
                lines.append(entry)
            if len(lines) >= limit:
                break
        return lines

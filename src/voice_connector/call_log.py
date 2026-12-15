"""One JSON line per voice connector call or refusal, never the spoken text.

Each line holds the time, the vendor (from the path), the tool, the verdict,
the duration in milliseconds and the length of any text argument. The text
itself is never written: a note spoken to ``echo_note`` (and, later, every
message sent by voice) stays out of the log.
"""

from __future__ import annotations

import datetime
import json
import logging
import threading
from pathlib import Path

from src import runtime_files

logger = logging.getLogger(__name__)

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
DEFAULT_LOG_PATH = PROJECT_ROOT / "webapp" / "voice-connector.log"

#: Written where a field does not apply, such as the tool of a refused request.
NONE = "-"


class CallLog:
    """Appends call lines to one file; safe to share across threads."""

    def __init__(self, path: Path = DEFAULT_LOG_PATH) -> None:
        self._path = Path(path)
        self._lock = threading.Lock()

    @property
    def path(self) -> Path:
        return self._path

    def record(
        self,
        *,
        vendor: str,
        tool: str,
        verdict: str,
        duration_ms: float,
        text_length: int = 0,
    ) -> None:
        """Append one line. A write failure is logged, never raised: the call
        it describes has already been answered."""
        line = json.dumps(
            {
                "time": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
                "vendor": vendor or NONE,
                "tool": tool or NONE,
                "verdict": verdict,
                "duration_ms": round(duration_ms, 1),
                "text_length": int(text_length),
            }
        )
        try:
            with self._lock:
                runtime_files.make_dirs(self._path.parent)
                with runtime_files.open_for_write(self._path, "a", encoding="utf-8") as handle:
                    handle.write(line + "\n")
        except OSError as exc:
            logger.warning(f"⚠️ voice connector: could not write the call log {self._path}: {exc}")

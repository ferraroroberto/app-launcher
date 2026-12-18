"""One JSON line per voice connector call or refusal, never the spoken text.

Each line holds the time, the vendor (from the path), the tool, the action it
carried out (a ``confirm_action`` runs a held stop or dispatch), the verdict
(``delivered``, ``queued``, ``not-armed``, ``refused:secret``...), the
duration in milliseconds, the length of any text argument and the target
session's short id (``-`` where a field does not apply). The text itself is
never written: a note spoken to ``echo_note`` and every message sent by voice
stay out of the log.
"""

from __future__ import annotations

import datetime
import json
import logging
import os
import threading
from pathlib import Path
from typing import Any, Dict, List, Optional

from src import runtime_files

logger = logging.getLogger(__name__)

# A call line is about 200 bytes, so this holds far more than the 20 lines
# Settings shows without reading a long-lived log whole.
_TAIL_BYTES = 64 * 1024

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
        session: str = "",
        action: str = "",
    ) -> None:
        """Append one line. A write failure is logged, never raised: the call
        it describes has already been answered."""
        line = json.dumps(
            {
                "time": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
                "vendor": vendor or NONE,
                "tool": tool or NONE,
                "action": action or NONE,
                "verdict": verdict,
                "duration_ms": round(duration_ms, 1),
                "text_length": int(text_length),
                "session": session or NONE,
            }
        )
        try:
            with self._lock:
                runtime_files.make_dirs(self._path.parent)
                with runtime_files.open_for_write(self._path, "a", encoding="utf-8") as handle:
                    handle.write(line + "\n")
        except OSError as exc:
            logger.warning(f"⚠️ voice connector: could not write the call log {self._path}: {exc}")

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

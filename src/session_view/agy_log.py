"""The Antigravity conversation log a hook row names.

Split from ``transcript_locate`` so the filesystem scans there stay clear of
the file-size band: this one is an exact lookup, with nothing to correlate.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Optional

# The two conversation logs, in the order a reader prefers them.
AGY_LOG_NAMES = ("transcript_full.jsonl", "transcript.jsonl")


def antigravity_row_transcript(raw: Any) -> Optional[Path]:
    """The conversation log an Antigravity hook row names, exactly.

    The row's ``transcript_path`` is the harness's own ``transcriptPath``,
    stamped with the launcher's session id, so no other lane's log can answer
    for this session. Prefers ``transcript_full.jsonl`` over the flat
    ``transcript.jsonl`` beside it, for the reason
    ``transcript_locate.find_antigravity_transcript`` gives; the flat file
    answers only for a conversation that has no full one. ``None`` when the row names nothing
    or neither file is on disk yet — never a scan, which could name a
    neighbour's conversation.
    """
    text = str(raw or "").strip()
    if not text:
        return None
    path = Path(text)
    if path.name in AGY_LOG_NAMES:
        candidates = [path.with_name(name) for name in AGY_LOG_NAMES]
    else:
        candidates = [path]
    for candidate in candidates:
        try:
            if candidate.is_file():
                return candidate
        except OSError:
            continue
    return None

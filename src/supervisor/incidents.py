"""Publish a flagged part into the chief's mailbox, once per incident.

One ``kind: "part-down"`` v2 event per part from the tick that first flags it
until a tick that no longer does, in the envelope fleet-config
``docs/chief-mailbox.md`` defines. The open incidents and their
``first_seen`` live in :data:`STATE_FILE`, so a webapp restart in the middle of
one publishes nothing new.

Only parts whose state was read this tick may close: a part the tick could not
see (the heal loop not running yet) keeps its incident open rather than
opening a second one when it is seen again. Best-effort: every failure is
logged and swallowed, and an event not written is retried next tick.
"""

from __future__ import annotations

import logging
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, Iterable, List, Optional

from src import runtime_files
from src._json_io import atomic_write_json, read_json_or
from src.chief_session_end import EVENT_VERSION
from src.chief_session_end import publish as publish_event
from src.supervisor import PartStatus

logger = logging.getLogger(__name__)

KIND = "part-down"
EVENT_NAME = "PartDown"
PROJECT_ROOT = Path(__file__).resolve().parents[2]
# Module-level so tests redirect it at a tmp_path (tests/conftest.py).
STATE_FILE = PROJECT_ROOT / "webapp" / "supervisor-open.json"

_lock = threading.Lock()


def _stamp(now: datetime) -> str:
    return now.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def read_open(path: Optional[Path] = None) -> Dict[str, str]:
    """The open incidents as ``{part id: first_seen}``; ``{}`` when unreadable."""
    raw = read_json_or(Path(path or STATE_FILE), {}, "supervisor open incidents", expect=dict)
    return {str(k): v for k, v in raw.items() if isinstance(v, str)}


def build_event(status: PartStatus, first_seen: str, now: datetime) -> Dict[str, object]:
    # One named session fills the envelope's identity fields; several leave them
    # null, since the event is then about none in particular.
    only = status.sessions[0] if len(status.sessions) == 1 else {}
    event: Dict[str, object] = {
        "v": EVENT_VERSION,
        "id": uuid.uuid4().hex,
        "kind": KIND,
        "event": EVENT_NAME,
        "part": status.id,
        "label": status.label,
        "reason": status.flag or status.reason,
        "recover": status.recover or None,
        "first_seen": first_seen,
        "launcher_sid": only.get("session_id") or None,
        "repo": only.get("repo") or None,
        "number": None,
        "agent": only.get("agent") or None,
        "dispatch_id": None,
        "ts": _stamp(now),
    }
    if status.sessions:
        event["sessions"] = [dict(s) for s in status.sessions]
    return event


def observe(
    statuses: List[PartStatus],
    seen: Iterable[str],
    inbox: Path,
    now: Optional[datetime] = None,
    *,
    path: Optional[Path] = None,
) -> List[Path]:
    """Open, publish and close incidents from one tick; returns the paths
    published. ``seen`` is every part id whose state this tick read."""
    moment = now or datetime.now(timezone.utc)
    target = Path(path or STATE_FILE)
    flagged = {s.id: s for s in statuses if s.flag}
    seen_ids = set(seen)
    published: List[Path] = []
    with _lock:
        before = read_open(target)
        opened = {k: v for k, v in before.items() if k in flagged or k not in seen_ids}
        for part_id in before.keys() - opened.keys():
            logger.info(f"✅ supervisor incident closed: {part_id} is no longer flagged")
        for part_id, status in flagged.items():
            if part_id in opened:
                continue
            first_seen = _stamp(moment)
            try:
                published.append(publish_event(inbox, build_event(status, first_seen, moment)))
            except Exception as exc:  # noqa: BLE001 — best effort, retried on the next tick
                logger.warning(f"⚠️ supervisor event for {part_id} not published: {exc}")
                continue
            opened[part_id] = first_seen
            logger.info(f"✅ supervisor event for {part_id} → {published[-1].name}")
        if opened != before:
            try:
                runtime_files.make_dirs(target.parent)
                atomic_write_json(target, opened)
            except (OSError, ValueError) as exc:
                logger.warning(f"⚠️ supervisor open incidents not saved: {exc}")
    return published

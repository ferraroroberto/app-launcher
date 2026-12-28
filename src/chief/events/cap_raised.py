"""Publish a "lane limit raised" event into the chief mailbox.

A Settings save that frees lane slots (a higher ``chief_worker_cap``, the cap
scope going ``all`` -> ``chief``, or a looser admission limit) writes a
``kind: "cap-raised"`` v2 event, so the standing chief refills the new slots at
once instead of waiting for some lane to finish. An admission event names its
setting in ``limit``, one event per loosened limit; a worker-cap event has no
``limit``. The doorbell (:mod:`app.webapp.chief_doorbell`) rings
for it like any pending event; nothing here rings it directly. The file format
in fleet-config ``docs/chief-mailbox.md`` is the whole interface; nothing here
imports from fleet-config.

A tightened or unchanged save frees nothing and writes nothing, and while the
worker cap is 0 neither does a scope switch or an admission limit. No chief-live
check: an event written while no chief runs is dropped by the readers past
their TTL. Non-canonical instances (a disposable gate webapp, a worktree)
never write the real mailbox. Best-effort: a failed write is logged and
swallowed, so it can never fail the settings save.
"""

from __future__ import annotations

import logging
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from src import instance_role
from src.chief_session_end import EVENT_VERSION
from src.chief_session_end import publish as publish_event

logger = logging.getLogger(__name__)

KIND = "cap-raised"
EVENT_NAME = "CapRaised"

#: The scope that counts every live session; switching away from it frees the
#: slots the user's own sessions were using.
_SCOPE_ALL = "all"
_SCOPE_CHIEF = "chief"

#: Each admission limit with the direction that frees room: 1 raised, -1 lowered
#: (a smaller free-memory minimum lets a lane start on a busier box).
_ADMISSION_FREES = {
    "admission_heavy_max": 1,
    "admission_cpu_max_pct": 1,
    "admission_free_mem_min_gb": -1,
}


def frees_slots(
    old_cap: int, new_cap: int, old_scope: str, new_scope: str
) -> bool:
    """Whether the change leaves the chief more room than before. A cap of 0
    has no slot for a scope switch to free."""
    return new_cap > old_cap or (
        new_cap > 0 and old_scope == _SCOPE_ALL and new_scope == _SCOPE_CHIEF
    )


def build_event(
    old: int,
    new: int,
    *,
    limit: Optional[str] = None,
    event_id: Optional[str] = None,
    now: Optional[datetime] = None,
) -> Dict[str, Any]:
    """The contract's field set. ``limit`` names the admission setting and is
    left out for the worker cap, whose ``old``/``new`` are equal on a scope
    switch."""
    event = {
        "v": EVENT_VERSION,
        "id": event_id or uuid.uuid4().hex,
        "kind": KIND,
        "event": EVENT_NAME,
        "old": old,
        "new": new,
        "launcher_sid": None,
        "repo": None,
        "number": None,
        "agent": None,
        "dispatch_id": None,
        "ts": (now or datetime.now(timezone.utc)).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    if limit is not None:
        event["limit"] = limit
    return event


def _freed_limits(old_cfg: Any, new_cfg: Any) -> List[Tuple[Optional[str], int, int]]:
    """``(limit, old, new)`` for each limit the save loosened; ``limit`` is
    ``None`` for the worker cap."""
    freed: List[Tuple[Optional[str], int, int]] = []
    old_cap = int(old_cfg.chief_worker_cap)
    new_cap = int(new_cfg.chief_worker_cap)
    if frees_slots(
        old_cap,
        new_cap,
        str(old_cfg.chief_worker_cap_scope),
        str(new_cfg.chief_worker_cap_scope),
    ):
        freed.append((None, old_cap, new_cap))
    if new_cap > 0:
        for limit, direction in _ADMISSION_FREES.items():
            old = int(getattr(old_cfg, limit))
            new = int(getattr(new_cfg, limit))
            if (new - old) * direction > 0:
                freed.append((limit, old, new))
    return freed


def publish_cap_raised(old_cfg: Any, new_cfg: Any) -> List[Path]:
    """Publish one cap-raised event per limit the save loosened; returns the
    files written."""
    paths: List[Path] = []
    try:
        freed = _freed_limits(old_cfg, new_cfg)
        if not freed:
            return paths
        canonical, reason = instance_role.canonical_instance()
        if not canonical:
            logger.info(f"ℹ️ cap-raised event skipped: non-canonical instance ({reason})")
            return paths
        for limit, old, new in freed:
            path = publish_event(
                Path(new_cfg.chief_inbox_dir), build_event(old, new, limit=limit)
            )
            paths.append(path)
            logger.info(
                f"✅ cap-raised event {limit or 'chief_worker_cap'} {old} → {new} → {path.name}"
            )
    except Exception as exc:  # noqa: BLE001 — never fail the settings save
        logger.warning(f"⚠️ cap-raised event not published: {exc}")
    return paths

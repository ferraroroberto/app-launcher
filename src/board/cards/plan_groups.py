"""The chief's plan grouped as the Board's plan card groups it.

The Python twin of ``app/webapp/static/board/plan-buckets.js``
(``groupPlanRows``) and of the group order in ``chief-plan.js``, for a reader
that has no page. ``tests/unit/static_ui/test_plan_groups.py`` runs both over
one fixture, so the two cannot drift.
"""

from __future__ import annotations

from typing import Any, Dict, Iterable, List, Mapping, Optional

from src.board.cards import backlog_buckets
from src.chief.planning.queue_status import QueueStatus, queue_status

CLOSED = "closed"
NOT_LOADED = "not_loaded"
NOT_AN_ISSUE = "not_an_issue"
OTHER = "other"

#: The card's groups in the order it draws them, with their headings.
CARD_GROUPS = (
    (backlog_buckets.QUEUED, "Queued"),
    (backlog_buckets.IN_PROGRESS, "In progress"),
    (backlog_buckets.WAITING, "Waiting on you"),
    (backlog_buckets.BLOCKED, "Blocked"),
    (backlog_buckets.UMBRELLA, "Umbrellas"),
    (NOT_LOADED, "Not loaded yet"),
    (OTHER, "Other"),
    (CLOSED, "Closed"),
)
_CLOSED_STATUSES = frozenset({QueueStatus.MERGED.value, QueueStatus.CLOSED.value})
#: The statuses of a row the chief set aside (``chief-plan.js`` ``PARKED_STATUSES``).
_HELD = (QueueStatus.PARKED, QueueStatus.WAITING_ROBERTO)  # term-name-exempt: the plan format's own status name


def is_held(row: Mapping[str, Any]) -> bool:
    return queue_status(row) in _HELD


def bucket_index(backlog: Iterable[Mapping[str, Any]]) -> Optional[Dict[backlog_buckets.Key, str]]:
    """Each open issue's bucket; ``None`` when the Backlog carries none yet."""
    index: Dict[backlog_buckets.Key, str] = {}
    loaded = False
    for card in backlog:
        bucket = card.get("bucket")
        if not isinstance(bucket, str):
            continue
        loaded = True
        key = backlog_buckets.issue_key(f"#{card.get('number')}", card.get("repo"))
        if key:
            index[key] = bucket
    return index if loaded else None


def row_shown(row: Mapping[str, Any], repo: Optional[str]) -> bool:
    """The Board's repo filter: a row that names no repo stays under any."""
    ref = str(row.get("ref") or "")
    own = str(row.get("repo") or "") or (ref.rsplit("#", 1)[0] if "#" in ref else "")
    return not repo or not own or own.lower() == repo.lower()


def group_rows(rows: Iterable[Mapping[str, Any]],
               index: Mapping[backlog_buckets.Key, str]) -> Dict[str, List[Mapping[str, Any]]]:
    """``{card group: rows}``, one row per issue (a repeat row is dropped)."""
    named = {name for name, _heading in CARD_GROUPS}
    groups: Dict[str, List[Mapping[str, Any]]] = {name: [] for name, _heading in CARD_GROUPS}
    seen = set()
    for row in rows:
        key = backlog_buckets.issue_key(row.get("ref"), row.get("repo"))
        if key is not None:
            if key in seen:
                continue
            seen.add(key)
        if key is None:
            bucket = NOT_AN_ISSUE
        elif key in index:
            bucket = index[key]
        else:
            status = str(row.get("status") or "").strip().lower()
            bucket = CLOSED if status in _CLOSED_STATUSES else NOT_LOADED
        groups[bucket if bucket in named else OTHER].append(row)
    return groups

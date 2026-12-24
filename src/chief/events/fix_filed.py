"""Publish a "fix filed" event into the chief mailbox.

The owner's File a fix on a Done row's proof doubt files a GitHub issue; this
writes one ``kind: "fix-filed"`` v2 event naming it, so the standing chief
queues it with a brief instead of the issue sitting unseen. ``repo`` and
``number`` are the new issue's, so a reader that does not know the kind still
shows ``<repo>#<number>: fix-filed``; the ``source_*`` fields name the Done row
it came from, and the excerpt says it in one line. Package sync's fix has no Done row, so it sends
null ``source_*`` fields and an excerpt of its own. The file format in
fleet-config ``docs/chief-mailbox.md`` is the whole interface.

Non-canonical instances (a disposable gate webapp, a worktree) never write the
real mailbox. Best-effort: the issue is already filed, so a failed write is
logged and reported, never raised.
"""

from __future__ import annotations

import logging
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Optional

from src import instance_role
from src.chief_session_end import EVENT_VERSION
from src.chief_session_end import publish as publish_event

logger = logging.getLogger(__name__)

KIND = "fix-filed"
EVENT_NAME = "FixFiled"

SENT = "sent"
SKIPPED = "skipped"
FAILED = "failed"


def build_event(
    repo: str,
    number: int,
    url: str,
    title: str,
    source: Dict[str, Any],
    *,
    now: Optional[datetime] = None,
    excerpt: Optional[str] = None,
) -> Dict[str, Any]:
    """The contract's field set for one filed fix."""
    excerpt = excerpt or (
        f"Filed from the proof judge's doubt on {source['repo']}#{source['issue']} "
        f"(PR #{source['pr']}): {title}"
    )
    return {
        "v": EVENT_VERSION,
        "id": uuid.uuid4().hex,
        "kind": KIND,
        "event": EVENT_NAME,
        "launcher_sid": None,
        "repo": repo,
        "number": number,
        "url": url,
        "source_repo": source["repo"],
        "source_issue": source["issue"],
        "source_pr": source["pr"],
        "agent": None,
        "dispatch_id": None,
        "excerpt": excerpt,
        "excerpt_source": "board",
        "ts": (now or datetime.now(timezone.utc)).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }


def publish_fix_filed(inbox: Path, repo: str, number: int, url: str, title: str,
                      source: Dict[str, Any], *, excerpt: Optional[str] = None) -> str:
    """Publish one fix-filed event; returns ``sent``, ``skipped`` or ``failed``."""
    canonical, reason = instance_role.canonical_instance()
    if not canonical:
        logger.info(f"ℹ️ fix-filed event for {repo}#{number} skipped: non-canonical instance ({reason})")
        return SKIPPED
    try:
        path = publish_event(inbox, build_event(repo, number, url, title, source, excerpt=excerpt))
    except OSError as exc:
        logger.warning(f"⚠️ fix-filed event for {repo}#{number} not published: {exc}")
        return FAILED
    logger.info(f"✅ fix-filed event {repo}#{number} → {path.name}")
    return SENT

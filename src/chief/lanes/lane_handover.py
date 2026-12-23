"""Hand a running session to the Chief, or take it back.

The chief knows its lanes by fleet-config's ``chief-managed.json``: the hooks
read it at every turn end to decide whether a session reports to the chief's
mailbox or to the owner. A session the owner started has no row. This module
decides which sessions can move, reads the issue a session works on, runs
fleet-config's ``chief_managed.py mark`` / ``unmark`` (the file's only writer),
and publishes the ``lane-handed`` / ``lane-released`` event that tells the chief
to add or drop the lane (contract: fleet-config ``docs/chief-mailbox.md``).

An unreadable registry is "unknown", never "not managed": no action is offered
and none is taken, because ``mark`` replaces a file it cannot parse.
"""

from __future__ import annotations

import logging
import os
import re
import subprocess
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import AbstractSet, Any, Dict, List, Mapping, NamedTuple, Optional

from src import instance_role
from src._json_io import read_json_or
from src.board.cards.card_summary import lane_issues
from src.chief import identity
from src.chief_session_end import EVENT_VERSION
from src.chief_session_end import publish as publish_event
from src.git_utils import run_git
from src.subprocess_flags import NO_WINDOW

logger = logging.getLogger(__name__)

HAND = "hand"
RELEASE = "release"
ACTIONS = (HAND, RELEASE)
_EVENTS = {HAND: ("lane-handed", "LaneHanded"), RELEASE: ("lane-released", "LaneReleased")}

SENT = "sent"
SKIPPED = "skipped"
FAILED = "failed"

#: The agents whose own hook publishes a turn end into the chief's mailbox. Any
#: other one would be marked and then never heard from.
REPORTING_AGENTS = frozenset({"claude", "codex", "pi"})
#: Sessions that answer to a Telegram chat, not to the owner's terminal.
_CHANNEL_PREFIXES = ("telegram:", "relay:")
CLI_TIMEOUT_SECONDS = 15.0

_WORKTREE_DIR = re.compile(r"^(?P<repo>.+)-wt-(?P<number>\d+)$")
_ISSUE_BRANCH = re.compile(r"^[a-z]+/(?P<number>\d+)(?:-|$)")


class HandoverError(Exception):
    """fleet-config's registry command did not confirm the change."""


class Issue(NamedTuple):
    repo: str
    number: int


def read_marks(path: Path) -> Optional[Dict[str, Any]]:
    """The chief's registry by session id; ``None`` when it is there but unreadable."""
    if not path.exists():
        return {}
    return read_json_or(path, None, "chief-managed registry", expect=dict)


def managed_state(sess: Mapping[str, Any], managed: Optional[AbstractSet[str]]) -> Optional[bool]:
    """Whether ``sess`` is the chief's (``True``), could be handed to it
    (``False``), or takes neither action (``None``).

    ``None`` covers the chief itself, a Telegram session, an ended one, an agent
    that never reports a turn end, and an unreadable registry.
    """
    healed = identity.reconcile_chief_label(dict(sess), sess.get("shared_name"))
    label = str(healed.get("label") or "")
    if label == identity.CHIEF_LABEL or (healed.get("kind") == "pty" and healed.get("name") == identity.CHIEF_LABEL):
        return None
    if label.startswith(_CHANNEL_PREFIXES) or sess.get("alive") is False or managed is None:
        return None
    if str(sess.get("session_id") or "") in managed:
        return True
    return False if str(sess.get("agent") or "claude").lower() in REPORTING_AGENTS else None


def session_repo(sess: Mapping[str, Any]) -> str:
    """The repo a session's folder belongs to: its name without a ``-wt-<N>`` tail."""
    name = Path(str(sess.get("project_dir") or "")).name
    match = _WORKTREE_DIR.match(name)
    return match["repo"] if match else name


def session_issue(sess: Mapping[str, Any], active_rows: Dict[str, Any]) -> Optional[Issue]:
    """The issue ``sess`` works on, or ``None`` when nothing names one.

    Its own active-issue marker first, then its worktree folder, then its
    folder's branch. A checkout is shared, so a branch whose issue another
    session has claimed says nothing about this one.
    """
    owners = lane_issues(active_rows, {})
    sid = str(sess.get("session_id") or "")
    if sid in owners:
        repo, _, number = owners[sid].rpartition("#")
        return Issue(repo, int(number))
    repo = session_repo(sess)
    folder = str(sess.get("project_dir") or "")
    match = _WORKTREE_DIR.match(Path(folder).name)
    if match is None and folder:
        match = _ISSUE_BRANCH.match(run_git(folder, ["rev-parse", "--abbrev-ref", "HEAD"]) or "")
        if match and f"{repo}#{match['number']}".lower() in {ref.lower() for ref in owners.values()}:
            return None
    return Issue(repo, int(match["number"])) if match and repo else None


def run_registry(fleet_config_dir: Path, registry: Path, args: List[str]) -> None:
    """Run ``chief_managed.py <args>`` against ``registry``; raises unless it confirms.

    The state folder is passed on, so the command writes the file this launcher reads.
    """
    python = fleet_config_dir / ".venv" / "Scripts" / "python.exe"
    script = fleet_config_dir / "skills" / "_lib" / "chief_managed.py"
    try:
        done = subprocess.run(
            [str(python), str(script), *args], capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=CLI_TIMEOUT_SECONDS,
            env={**os.environ, "CLAUDE_HOOKS_STATE_DIR": str(registry.parent)},
            creationflags=NO_WINDOW,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise HandoverError(f"chief_managed.py did not run: {exc}") from exc
    if done.returncode != 0:
        detail = (done.stderr.strip().splitlines() or ["no output"])[-1]
        raise HandoverError(f"chief_managed.py exited {done.returncode}: {detail}")


def build_event(action: str, sess: Mapping[str, Any], row: Mapping[str, Any]) -> Dict[str, Any]:
    """The contract's field set; ``row`` is the registry row written or removed."""
    kind, name = _EVENTS[action]
    number = row.get("number")
    return {
        "v": EVENT_VERSION,
        "id": uuid.uuid4().hex,
        "kind": kind,
        "event": name,
        "launcher_sid": sess.get("session_id"),
        "repo": row.get("repo") or None,
        "number": number if isinstance(number, int) else None,
        "agent": sess.get("agent") or "claude",
        "dispatch_id": row.get("dispatch_id") or None,
        "ts": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }


def publish(inbox: Path, event: Dict[str, Any]) -> str:
    """Tell the chief; returns ``sent``, ``skipped`` or ``failed``, never raises.

    The registry change already stands. A gate webapp or a worktree never writes
    the real mailbox.
    """
    sid = str(event["launcher_sid"])[:8]
    canonical, reason = instance_role.canonical_instance()
    if not canonical:
        logger.info(f"ℹ️ {event['kind']} event for {sid} skipped: non-canonical instance ({reason})")
        return SKIPPED
    try:
        path = publish_event(inbox, event)
    except OSError as exc:
        logger.warning(f"⚠️ {event['kind']} event for {sid} not published: {exc}")
        return FAILED
    logger.info(f"✅ {event['kind']} event for {sid} → {path.name}")
    return SENT

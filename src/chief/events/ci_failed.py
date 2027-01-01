"""Publish a red GitHub CI run into the chief mailbox.

One ``kind: "ci-failed"`` v2 event per failed default-branch run, in the
format fleet-config ``docs/chief-mailbox.md`` defines; nothing here imports
from fleet-config. :func:`observe` runs after every CI sweep
(:mod:`src.board.ci.ci_runs`) with the readable repos' results.

An adopter's red inside the Mac nightly (:mod:`src.board.ci.ci_nightly`) is
published for the adopter, with the failed legs as ``failed_jobs``.

Dedupe is ``repo`` + ``run_id``, kept in :data:`SEEN_FILE` across restarts.
A repo seen for the first time is only recorded, never published, so turning
the feature on (or a fresh install) never backfills history. For an adopter
red the first sight that counts is the host repo's, and its ids are kept under
``<adopter>@<workflow>``, apart from the adopter's own runs. Every red run is
recorded whether or not it was published: a run that went red while the
switch was off or no chief was running stays quiet afterwards, the way a Job
failure does.

A run is published only when, checked cheapest first:

* ``WebappConfig.chief_ci_failures`` is on;
* this is the canonical instance, so a gate webapp or worktree never writes
  the real mailbox;
* the session-host lists a live chief (unreadable is "not confirmed": none).

Best-effort: every failure is logged and swallowed.
"""

from __future__ import annotations

import json
import logging
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from src import instance_role, runtime_files, web_push
from src._json_io import atomic_write_json, read_json_or
from src.board.ci import ci_runs
from src.chief.events import ci_bumps
from src.chief.events.job_failed import chief_live
from src.chief_session_end import EVENT_VERSION
from src.chief_session_end import publish as publish_event

logger = logging.getLogger(__name__)

KIND = "ci-failed"
PROJECT_ROOT = Path(__file__).resolve().parents[3]
# Module-level so tests redirect it at a tmp_path (tests/conftest.py).
SEEN_FILE = PROJECT_ROOT / "webapp" / "ci-failed-seen.json"
#: Far more run ids per repo than one sweep can show as red at once.
MAX_PER_REPO = 50
_EXCERPT_UNAVAILABLE = "the launcher reads no CI logs; the run page has them"

_lock = threading.Lock()


def read_seen(path: Optional[Path] = None) -> Dict[str, List[int]]:
    """The recorded run ids per repo; ``{}`` when nothing readable is on file."""
    target = Path(path or SEEN_FILE)
    raw = read_json_or(target, {}, "ci-failed seen runs", expect=dict)
    return {
        str(repo): [i for i in ids if isinstance(i, int)][-MAX_PER_REPO:]
        for repo, ids in raw.items() if isinstance(ids, list)
    }


def build_event(
    repo: str, red: Dict[str, Any], *, bumps: ci_bumps.Bumps = None, now: Optional[datetime] = None,
) -> Dict[str, Any]:
    host = red.get("host")
    stamp = (now or datetime.now(timezone.utc)).strftime("%Y-%m-%dT%H:%M:%SZ")
    event = {
        "v": EVENT_VERSION,
        "id": uuid.uuid4().hex,
        "kind": KIND,
        "repo": repo,
        "workflow": red.get("workflow"),
        "run_id": red.get("run_id"),
        "run_url": red.get("run_url"),
        "head_sha": red.get("head_sha"),
        "event": red.get("event"),
        "conclusion": red.get("conclusion"),
        "created_at": red.get("created_at"),
        # Only an adopter red has them in hand (its nightly legs). Naming a
        # plain run's jobs would cost a call per run; the chief reads the run.
        "failed_jobs": list(red.get("legs") or []),
        "launcher_sid": None,
        "number": None,
        "agent": None,
        "dispatch_id": None,
        "ts": stamp,
        "excerpt": None,
        "excerpt_source": None,
        # An adopter's run id does not resolve in the adopter's repo.
        "excerpt_unavailable": (
            f"the run is in {host} ({red.get('workflow')}), not in {repo}: read it there (see url)"
            if host else _EXCERPT_UNAVAILABLE
        ),
    }
    # Absent means no bump since the last green run; unread is ``unknown``.
    if bumps:
        event["package_bumps"] = bumps
    return event


def _may_publish(cfg: Any) -> bool:
    if getattr(cfg, "chief_ci_failures", False) is not True:
        return False
    canonical, reason = instance_role.canonical_instance()
    if not canonical:
        logger.info(f"ℹ️ ci-failed event skipped: non-canonical instance ({reason})")
        return False
    return chief_live(cfg, KIND) is True


def is_nightly(red: Dict[str, Any]) -> bool:
    """An adopter's red inside the Mac nightly, or a red run of a nightly workflow."""
    return bool(red.get("host")) or "nightly" in str(red.get("workflow") or "").lower()


def _push_nightlies(fresh: List[Tuple[str, str, Dict[str, Any]]]) -> None:
    """The web push for each newly red nightly, whatever the chief's switch says."""
    for _key, repo, red in fresh:
        if is_nightly(red):
            web_push.notify(
                web_push.KIND_FAILED, f"ci:{repo}:{red.get('workflow')}:{red.get('run_id')}",
                f"Board: {repo} nightly failed", f"{red.get('workflow') or 'nightly'} is red",
                "/?board=other",
            )


def observe(cfg: Any, results: Dict[str, Dict[str, Any]], *, path: Optional[Path] = None) -> List[Path]:
    """Record the sweep's red runs and publish the new ones; returns the paths."""
    target = Path(path or SEEN_FILE)
    published: List[Path] = []
    with _lock:
        seen = read_seen(target)
        before = json.dumps(seen, sort_keys=True)
        known_before = frozenset(seen)
        fresh: List[Tuple[str, str, Dict[str, Any]]] = []  # (seen key, repo, red run)

        def record(key: str, repo: str, reds: List[Dict[str, Any]], *, publishable: bool) -> None:
            known = seen.get(key, [])
            if publishable:
                fresh.extend((key, repo, r) for r in reds if r.get("run_id") not in known)
            new = [r["run_id"] for r in reds if isinstance(r.get("run_id"), int) and r["run_id"] not in known]
            seen[key] = (known + new)[-MAX_PER_REPO:]

        for repo, result in results.items():
            if result.get("state") == ci_runs.STATE_UNKNOWN:
                continue
            record(repo, repo, result.get("red") or [], publishable=repo in known_before)
            for red in result.get("adopters") or []:
                key = f"{red['repo']}@{red['workflow']}"
                record(key, red["repo"], [red], publishable=repo in known_before)
        if fresh and _may_publish(cfg):
            for key, repo, red in fresh:
                try:
                    event = build_event(repo, red, bumps=ci_bumps.since_green(cfg.github_owner, repo, red))
                    published.append(publish_event(Path(cfg.chief_inbox_dir), event))
                except Exception as exc:  # noqa: BLE001 — best effort, logged
                    logger.warning(f"⚠️ ci-failed event for {repo} run {red.get('run_id')} not published: {exc}")
                    seen[key] = [i for i in seen[key] if i != red.get("run_id")]
                    continue
                logger.info(f"✅ ci-failed event for {repo} run {red.get('run_id')} → {published[-1].name}")
        _push_nightlies(fresh)
        if json.dumps(seen, sort_keys=True) == before:
            return published
        try:
            runtime_files.make_dirs(target.parent)
            atomic_write_json(target, seen)
        except (OSError, ValueError) as exc:
            logger.warning(f"⚠️ ci-failed seen runs not saved: {exc}")
    return published

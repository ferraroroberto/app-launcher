"""Red GitHub CI on each fleet repo's default branch, for the Board and the chief.

The Board's GitHub refresh (the ↻ tap's ``POST /api/board/github/refresh``,
or the server's own while a Board is viewed) starts
:func:`start_refresh`, which reads every fleet repo that has a workflow file
with one ``gh api .../actions/runs`` call each and replaces the in-memory
cache. ``GET /api/board`` turns the cache into cards with :func:`board_cards`,
a pure memory read. After each refresh the readable results go to
:func:`src.chief.events.ci_failed.observe`, which publishes the chief's mailbox event.

The repo that hosts the Mac nightly also carries ``adopters``: other repos'
reds inside its green run (:mod:`src.board.ci.ci_nightly`), shown and published
under the adopter's name.

A repo is ``red`` when the latest finished run of any of its workflows failed,
``green`` when none did, and ``unknown`` when its runs could not be read or
its default branch could not be named: an unreadable repo is never green.
"""

from __future__ import annotations

import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, List, Optional, Tuple

from src import fleet_scope
from src.board.cards.attention_state import AttentionState
from src.board.ci import ci_dismissed, ci_nightly
from src.board.live.state import age_seconds, parse_iso
from src.clients import github as github_client
from src.git_utils import run_git

logger = logging.getLogger(__name__)

STATE_RED = "red"
STATE_GREEN = "green"
STATE_UNKNOWN = "unknown"

#: The conclusions the mailbox contract calls a failure.
RED_CONCLUSIONS = frozenset({"failure", "timed_out", "startup_failure"})
#: GitHub's run status once a run has finished.
_GH_COMPLETED = "completed"
#: A run that ends neither way (cancelled, skipped, neutral) says nothing
#: about the branch, so the streak looks past it.
_GREEN_CONCLUSIONS = frozenset({"success"})
#: The Actions state of a workflow that still runs; any other state (disabled,
#: deleted) is a workflow whose last red run is permanent.
_ACTIVE = "active"

#: The open Board's own refresh comes once per view TTL (five minutes); a tap
#: can come sooner, but one fleet sweep a minute is the most GitHub ever sees.
REFRESH_COOLDOWN_SECONDS = 60
#: A handful of ``gh`` calls in flight keeps a sweep of ~30 repos short.
_WORKERS = 4
#: A remembered default branch is re-read at least this often even when its
#: ref file looks unchanged, so a change the stat cannot see still lands.
DEFAULT_BRANCH_TTL_SECONDS = 3600

_lock = threading.Lock()
_cache: Dict[str, Any] = {"fetched_at": None, "repos": {}, "error": None, "refreshing": False}
_last_refresh_started: Optional[float] = None
_refresh_thread: Optional[threading.Thread] = None
#: repo path -> (ref-file signature, monotonic time read, branch or None).
_branch_cache: Dict[str, Tuple[Optional[int], float, Optional[str]]] = {}


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def ci_repos(fleet_config_dir: str, projects_dir: str) -> List[Dict[str, Any]]:
    """The fleet's non-dormant repos that hold a workflow file, with their paths.

    Raises :class:`RuntimeError` when the fleet repo list cannot be read.
    """
    scope = fleet_scope.list_repos(fleet_config_dir)
    if not scope["available"]:
        raise RuntimeError(f"fleet repo list unreadable: {scope['reason']}")
    repos = []
    for row in scope["repos"]:
        if row["status"] == fleet_scope.DORMANT:
            continue
        path = Path(projects_dir) / row["name"]
        workflows = path / ".github" / "workflows"
        if any(workflows.glob("*.yml")) or any(workflows.glob("*.yaml")):
            repos.append({"name": row["name"], "path": path})
    return repos


def _origin_head_signature(repo_path: Path) -> Optional[int]:
    """The ``origin/HEAD`` ref file's mtime, or ``None`` when it cannot be seen.

    ``origin/HEAD`` is a symbolic ref, which git keeps as a loose file, so a
    ``remote set-head`` or a re-clone rewrites this one file. A worktree
    (``.git`` is a file) or an unset ref has no signature; its answer lives on
    the TTL alone.
    """
    try:
        return (Path(repo_path) / ".git" / "refs" / "remotes" / "origin" / "HEAD").stat().st_mtime_ns
    except OSError:
        return None


def default_branch(repo_path: Path, *, now: Optional[float] = None) -> Optional[str]:
    """The branch ``origin/HEAD`` names in the local clone, else ``None``.

    Remembered per repo: every refresh asks for every CI repo and the answer
    changes only with the ref file, so ``git`` runs again only on a new
    ref-file signature or once :data:`DEFAULT_BRANCH_TTL_SECONDS` has passed.
    A ``None`` is remembered the same way; a ref that appears later changes the
    signature and is read at once.
    """
    tick = time.monotonic() if now is None else now
    key = str(repo_path)
    signature = _origin_head_signature(repo_path)
    with _lock:
        hit = _branch_cache.get(key)
    if hit is not None and hit[0] == signature and tick - hit[1] < DEFAULT_BRANCH_TTL_SECONDS:
        return hit[2]
    ref = run_git(repo_path, ["symbolic-ref", "--short", "refs/remotes/origin/HEAD"])
    branch = (ref[len("origin/"):] or None) if ref and ref.startswith("origin/") else None
    with _lock:
        _branch_cache[key] = (signature, tick, branch)
    return branch


def _decisive_runs(runs: List[Dict[str, Any]]) -> Dict[Any, List[Dict[str, Any]]]:
    """``runs`` that finished red or green, per workflow, newest first."""
    by_workflow: Dict[Any, List[Dict[str, Any]]] = {}
    for run in runs:
        if run.get("status") != _GH_COMPLETED:
            continue
        conclusion = run.get("conclusion")
        if conclusion not in RED_CONCLUSIONS and conclusion not in _GREEN_CONCLUSIONS:
            continue
        by_workflow.setdefault(run.get("workflow_id") or run.get("name"), []).append(run)
    return by_workflow


def summarize(
    runs: List[Dict[str, Any]], states: Optional[Dict[Any, str]] = None,
) -> List[Dict[str, Any]]:
    """The red workflows among ``runs`` (newest first): one entry per workflow.

    Each entry is the workflow's latest finished run, with ``red_since`` the
    creation time of the oldest failure in its unbroken red streak and
    ``green_sha`` the commit of the green run before it (``None`` when ``runs``
    holds none). A workflow
    that ``states`` (workflow id to Actions state) lists as anything but
    ``active`` is dropped: no newer run can clear its last red one. A workflow
    ``states`` does not name, or no ``states`` at all, keeps its entry.
    """
    red = []
    for decisive in _decisive_runs(runs).values():
        latest = decisive[0]
        if latest.get("conclusion") not in RED_CONCLUSIONS:
            continue
        if states and states.get(latest.get("workflow_id"), _ACTIVE) != _ACTIVE:
            continue
        streak_start = latest
        green_sha = None
        for run in decisive[1:]:
            if run.get("conclusion") not in RED_CONCLUSIONS:
                green_sha = run.get("head_sha")
                break
            streak_start = run
        red.append({
            "workflow": str(latest.get("name") or "?"),
            "run_id": latest.get("id"),
            "run_url": latest.get("html_url"),
            "head_sha": latest.get("head_sha"),
            "event": latest.get("event"),
            "conclusion": latest.get("conclusion"),
            "created_at": latest.get("created_at"),
            "red_since": streak_start.get("created_at"),
            "green_sha": green_sha,
        })
    return red


def _drop_inactive(
    owner: str, repo: str, runs: List[Dict[str, Any]], red: List[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    """``red`` without the workflows GitHub reports as not active.

    Read only when something is red. A state that cannot be read keeps every
    card, as before: unreadable is never "inactive".
    """
    try:
        states = github_client.workflow_states(owner, repo)
    except github_client.GhError as exc:
        logger.info("ℹ️ CI runs: %s workflow states unreadable, keeping red cards: %s", repo, exc)
        return red
    kept = summarize(runs, states)
    if len(kept) != len(red):
        logger.info("ℹ️ CI runs: %s dropped %d red workflow(s) that are not active", repo, len(red) - len(kept))
    return kept


def _read_adopters(owner: str, repo: str, runs: List[Dict[str, Any]]) -> Dict[str, Any]:
    """The adopter keys of ``repo``'s result: empty unless its nightly ended green.

    ``adopters_error`` means the job list did not read, so the adopters' state
    is unknown rather than clean.
    """
    nights = next((
        decisive for decisive in _decisive_runs(runs).values()
        if decisive[0].get("path") == ci_nightly.WORKFLOW_PATH
    ), [])
    latest = nights[0] if nights else None
    if latest is None or latest.get("conclusion") not in _GREEN_CONCLUSIONS:
        return {}
    try:
        jobs = github_client.run_jobs(owner, repo, latest.get("id"))
    except github_client.GhError as exc:
        logger.warning("⚠️ CI runs: %s nightly run %s jobs unread: %s", repo, latest.get("id"), exc)
        return {"adopters_error": f"nightly adopter jobs not read: {exc}"}
    reds = ci_nightly.adopter_reds(repo, latest, jobs)
    for red in reds:
        red["earlier_runs"] = [night.get("id") for night in nights[1:]]
    if not reds:
        return {}
    try:
        states = github_client.workflow_states(owner, repo)
    except github_client.GhError as exc:
        logger.info("ℹ️ CI runs: %s workflow states unreadable, keeping adopter cards: %s", repo, exc)
        states = {}
    if states.get(latest.get("workflow_id"), _ACTIVE) != _ACTIVE:
        return {}
    logger.info(
        "ℹ️ CI runs: %s nightly run %s has %d adopter red(s): %s",
        repo, latest.get("id"), len(reds), ", ".join(r["repo"] for r in reds),
    )
    return {"adopters": reds}


def read_repo(owner: str, repo: Dict[str, Any]) -> Dict[str, Any]:
    """One repo's CI state; every failure is an ``unknown`` with its reason."""
    branch = default_branch(repo["path"])
    if branch is None:
        return {"state": STATE_UNKNOWN, "reason": "default branch not known (origin/HEAD unset)", "red": []}
    try:
        runs = github_client.workflow_runs(owner, repo["name"], branch)
    except github_client.GhError as exc:
        return {"state": STATE_UNKNOWN, "reason": str(exc), "branch": branch, "red": []}
    red = summarize(runs)
    if red:
        red = _drop_inactive(owner, repo["name"], runs, red)
    return {
        "state": STATE_RED if red else STATE_GREEN, "reason": "", "branch": branch, "red": red,
        **_read_adopters(owner, repo["name"], runs),
    }


def refresh(
    owner: str,
    fleet_config_dir: str,
    projects_dir: str,
    on_result: Optional[Callable[[Dict[str, Dict[str, Any]]], None]] = None,
) -> Dict[str, Any]:
    """Read every CI repo now and replace the cache; ``on_result`` sees the repos."""
    fetched_at = _now_iso()
    try:
        repos = ci_repos(fleet_config_dir, projects_dir)
        with ThreadPoolExecutor(max_workers=_WORKERS, thread_name_prefix="ci-runs") as pool:
            states = list(pool.map(lambda r: read_repo(owner, r), repos))
        results = {repo["name"]: state for repo, state in zip(repos, states, strict=True)}
    except Exception as exc:  # noqa: BLE001 — a failed sweep keeps the older data
        logger.warning("⚠️ CI runs: sweep failed: %s", exc)
        with _lock:
            _cache.update(error=str(exc), refreshing=False)
        return snapshot()
    with _lock:
        _cache.update(fetched_at=fetched_at, repos=results, error=None, refreshing=False)
    counts = {s: sum(1 for r in results.values() if r["state"] == s)
              for s in (STATE_RED, STATE_GREEN, STATE_UNKNOWN)}
    logger.info(
        "✅ CI runs: %d repos, %d red, %d green, %d unknown",
        len(results), counts[STATE_RED], counts[STATE_GREEN], counts[STATE_UNKNOWN],
    )
    if on_result is not None:
        try:
            on_result(results)
        except Exception as exc:  # noqa: BLE001 — the Board's data is already in
            logger.warning("⚠️ CI runs: result hook failed: %s", exc)
    return snapshot()


def start_refresh(
    owner: str,
    fleet_config_dir: str,
    projects_dir: str,
    on_result: Optional[Callable[[Dict[str, Dict[str, Any]]], None]] = None,
    *,
    now: Optional[float] = None,
) -> bool:
    """Refresh in a background thread unless one runs or ran within the cooldown."""
    global _last_refresh_started, _refresh_thread
    tick = time.monotonic() if now is None else now
    with _lock:
        if _cache["refreshing"]:
            return False
        if _last_refresh_started is not None and tick - _last_refresh_started < REFRESH_COOLDOWN_SECONDS:
            return False
        _cache["refreshing"] = True
        _last_refresh_started = tick
    thread = threading.Thread(
        target=refresh, args=(owner, fleet_config_dir, projects_dir, on_result),
        name="ci-runs-refresh", daemon=True,
    )
    thread.start()
    _refresh_thread = thread
    return True


def join_refresh(timeout: float) -> bool:
    """Wait for the background sweep; ``False`` when it still runs after ``timeout``."""
    thread = _refresh_thread
    if thread is None:
        return True
    thread.join(timeout)
    return not thread.is_alive()


def snapshot() -> Dict[str, Any]:
    """The cached sweep — a pure memory read, safe on every poll."""
    with _lock:
        return {**_cache, "repos": dict(_cache["repos"])}


def section(snap: Dict[str, Any]) -> Dict[str, Any]:
    """The Board payload's ``ci`` block: ``available: false`` until a sweep lands."""
    return {
        "available": snap.get("fetched_at") is not None,
        "fetched_at": snap.get("fetched_at"),
        "error": snap.get("error"),
        "refreshing": bool(snap.get("refreshing")),
    }


def _red_entries(snap: Dict[str, Any]) -> Iterator[Tuple[str, Dict[str, Any]]]:
    """Every red run as ``(repo, entry)``: each repo's own and the adopter reds."""
    for name, result in (snap.get("repos") or {}).items():
        for red in result.get("red") or []:
            yield name, red
        for red in result.get("adopters") or []:
            yield red["repo"], red


def board_cards(
    snap: Dict[str, Any],
    *,
    now: Optional[datetime] = None,
    dismissed: Optional[ci_dismissed.Dismissed] = None,
) -> List[Dict[str, Any]]:
    """One ``failed`` card per red workflow, one ``unknown`` card per unreadable repo
    or unread nightly job list, sorted by repo.

    A red run the owner dismissed makes no card; the workflow's next red run
    does. ``dismissed`` defaults to the file's marks.
    """
    moment = now or datetime.now(timezone.utc)
    if dismissed is None:
        dismissed = ci_dismissed.read_dismissed()
    cards: List[Dict[str, Any]] = []
    for name, result in (snap.get("repos") or {}).items():
        unknown = result["state"] == STATE_UNKNOWN
        unread = (result.get("reason") or "") if unknown else result.get("adopters_error")
        if unread is not None:
            cards.append({
                "kind": "ci", "repo": name, "state": AttentionState.UNKNOWN, "workflow": None,
                "run_url": None, "age_seconds": None, "error": unread,
            })
    for name, red in _red_entries(snap):
        if ci_dismissed.is_dismissed(dismissed, name, red["workflow"], red["run_id"]):
            continue
        since = parse_iso(red.get("red_since"))
        cards.append({
            "kind": "ci", "repo": name, "state": AttentionState.FAILED,
            "workflow": red["workflow"], "run_id": red["run_id"],
            "run_url": red.get("run_url"), "conclusion": red.get("conclusion"),
            "age_seconds": age_seconds(since, moment) if since else None,
            "error": None,
        })
    cards.sort(key=lambda card: card["repo"])
    return cards


def is_red_run(snap: Dict[str, Any], repo: str, workflow: str, run_id: object) -> bool:
    """True when ``run_id`` is ``repo``'s ``workflow``'s current red run in ``snap``."""
    return any(
        name == repo and red["workflow"] == workflow and red["run_id"] == run_id
        for name, red in _red_entries(snap)
    )


def reset_ci_cache() -> None:
    """Test helper — restore the pristine empty cache."""
    global _last_refresh_started
    with _lock:
        _cache.update(fetched_at=None, repos={}, error=None, refreshing=False)
        _last_refresh_started = None
        _branch_cache.clear()

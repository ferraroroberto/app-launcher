"""The worktree sweep's passes and the owner's decisions on what is left.

A pass runs fleet-config's read pass and, when asked to apply, removes the
``finished`` worktrees. The ``has-work`` and ``unknown`` ones become the Board's
"Leftover worktrees" list, held in memory so the 5 s Board poll only copies it.
Passes and removals hold one lock, so two never work on one tree at once. Keep
has its own, so a tap never waits out a running pass.

The list's ``state`` keeps four answers apart: ``unread`` (no pass yet), ``ok``,
``unavailable`` (fleet-config cannot serve it) and ``unknown`` (the pass failed).
Only ``ok`` makes the count mean anything.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from src import runtime_files
from src._json_io import read_json_or
from src.clients import github as github_client
from src.git_utils import run_git
from src.worktrees.contract import Cards, SweepContract, SweepUnavailable
from src.worktrees.facts import Facts, read_facts

logger = logging.getLogger(__name__)

KEEPS_FILE = Path(__file__).resolve().parents[2] / "webapp" / "worktree-keeps.json"

UNREAD = "unread"
OK = "ok"
UNAVAILABLE = "unavailable"
UNKNOWN = "unknown"


class NotListed(Exception):
    """No leftover has that id; the list has moved on."""


class Refused(Exception):
    """Nothing was done; the message says why."""


@dataclass(frozen=True)
class Settings:
    fleet_config_dir: str
    projects_dir: str
    github_owner: str


def _kept_text(code: int, reason: str) -> str:
    """What the owner reads when the safe helper left the tree: its reason, never its exit code."""
    if not reason:
        return "Kept: the safe helper left it in place without saying why."
    # Exit 2 refused before touching anything; anything else started and could not finish.
    return f"Kept: {reason}" if code == 2 else f"Not fully removed: {reason}"


def _key(path: Path) -> str:
    return os.path.normcase(os.path.abspath(str(path)))


class WorktreeSweep:
    def __init__(
        self,
        *,
        load: Callable[[str], Any] = SweepContract.load,
        facts: Callable[[Path], Facts] = read_facts,
        issue_state: Callable[[str, str, int], Tuple[str, Optional[str]]] = github_client.issue_state,
        keeps_file: Path = KEEPS_FILE,
    ) -> None:
        self._load = load
        self._facts = facts
        self._issue_state = issue_state
        self._keeps_file = keeps_file
        self._work = threading.Lock()
        self._keeps_lock = threading.Lock()
        self._jobs_lock = threading.Lock()
        # id -> {"outcome": removing | kept | failed, "message": str}: the removals the
        # owner started. A settled one stays on its row until the next tap or until
        # the row leaves the list.
        self._jobs: Dict[str, Dict[str, str]] = {}
        # The last removal that went, for the line under the rows once its row is gone.
        self._last_removed: Optional[Dict[str, str]] = None
        self._state = UNREAD
        self._reason = ""
        self._scanned_at: Optional[str] = None
        self._scanned_tick: Optional[float] = None
        # id -> (the row the Board shows, its folder). Replaced whole, never
        # edited in place, so a poll reads it without the lock.
        self._items: Dict[str, Tuple[Dict[str, Any], Path]] = {}

    # ------------------------------------------------------------ reading

    def age_seconds(self) -> Optional[float]:
        """Since the last pass ended; ``None`` before the first."""
        return None if self._scanned_tick is None else time.monotonic() - self._scanned_tick

    def section(self) -> Dict[str, Any]:
        keeps = self._read_keeps()
        rows = [row for row, _ in self._items.values()]
        kept = [r for r in rows if r["mark"] and keeps.get(r["key"]) == r["mark"]]
        return {
            "state": self._state,
            "reason": self._reason,
            "scanned_at": self._scanned_at,
            "items": [{k: v for k, v in r.items() if k != "key"} for r in rows if r not in kept],
            "kept": len(kept),
            "removals": self._removals(),
            "last_removal": self._last_removed,
        }

    def _removals(self) -> Dict[str, Dict[str, str]]:
        with self._jobs_lock:
            return {wid: dict(job) for wid, job in self._jobs.items()}

    def path_of(self, wid: str) -> Path:
        entry = self._items.get(wid)
        if entry is None:
            raise NotListed(wid)
        return entry[1]

    # ------------------------------------------------------------ passes

    def run_pass(self, settings: Settings, cards: Callable[[], Cards], *, apply: bool) -> None:
        """One read pass, then the ``finished`` removals when ``apply``."""
        with self._work:
            try:
                contract = self._load(settings.fleet_config_dir)
                findings = contract.scan(Path(settings.projects_dir), cards())
                failed = self._remove_finished(contract, findings) if apply else []
                leftovers = [
                    f for f in findings
                    if f.cls in (contract.sweep.HAS_WORK, contract.sweep.UNKNOWN)
                ]
                items = {}
                for finding in leftovers + failed:
                    row = self._row(contract, settings, finding)
                    items[row["id"]] = (row, Path(finding.path))
            except SweepUnavailable as exc:
                self._finish(UNAVAILABLE, str(exc), {})
            except Exception as exc:  # noqa: BLE001 — a failed pass is unknown, never empty
                logger.exception("❌ worktree sweep failed")
                self._finish(UNKNOWN, f"The sweep failed: {type(exc).__name__}", {})
            else:
                self._finish(OK, "", items)
                self._prune_keeps()

    def _finish(self, state: str, reason: str, items: Dict[str, Tuple[Dict[str, Any], Path]]) -> None:
        self._items = items
        with self._jobs_lock:
            self._jobs = {w: j for w, j in self._jobs.items() if w in items or j["outcome"] == "removing"}
        self._state, self._reason = state, reason
        self._scanned_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
        self._scanned_tick = time.monotonic()

    def _remove_finished(self, contract: Any, findings: List[Any]) -> List[Any]:
        """The finished trees that were attempted and did not go."""
        failed = []
        for finding in contract.remove_finished(findings):
            if finding.outcome == "REMOVED":
                logger.info("✅ worktree sweep: removed %s (finished)", finding.name)
            elif finding.outcome.startswith("STAYS"):
                logger.warning("⚠️ worktree sweep: %s not removed: %s", finding.name, finding.outcome)
                finding.evidence = f"Finished, but it could not be removed: {finding.outcome}"
                failed.append(finding)
        return failed

    def _row(self, contract: Any, settings: Settings, finding: Any) -> Dict[str, Any]:
        path = Path(finding.path)
        # A linked worktree's .git is a file; a primary checkout is listed only
        # as unreadable and takes no action.
        linked = (path / ".git").is_file()
        facts = self._facts(path) if linked else Facts()
        repo, number = contract.parse_name(path.name)
        removable = linked and contract.removable(path.name)
        if repo is None:
            common = run_git(path, ["rev-parse", "--path-format=absolute", "--git-common-dir"]) if linked else None
            repo = Path(common).parent.name if common else path.name
        issue, closed_at = "none", None
        if number is not None:
            try:
                issue, closed_at = self._issue_state(settings.github_owner, repo, number)
            except github_client.GhError as exc:
                logger.warning("⚠️ worktree sweep: %s#%s state unread: %s", repo, number, exc)
                issue = "unknown"
        has_work = finding.cls == contract.sweep.HAS_WORK
        return {
            "key": _key(path),
            "id": hashlib.sha256(_key(path).encode("utf-8")).hexdigest()[:12],
            "name": path.name,
            "repo": repo,
            "number": number,
            "state": "has-work" if has_work else "unknown",
            # An unknown tree's own words say what could not be established.
            "why": "" if has_work else finding.evidence,
            "branch": facts.branch,
            "files": facts.files,
            "unpushed": facts.unpushed,
            "ahead": facts.ahead,
            "last_touched": facts.last_touched,
            "mark": facts.mark,
            "issue": issue,
            "closed_at": closed_at,
            "can_view": linked,
            "can_remove": removable,
        }

    # ------------------------------------------------------------ keep

    def _read_keeps(self) -> Dict[str, str]:
        return read_json_or(self._keeps_file, {}, "worktree keeps", expect=dict)

    def _write_keeps(self, keeps: Dict[str, str]) -> None:
        runtime_files.make_dirs(self._keeps_file.parent)
        runtime_files.save_text(self._keeps_file, json.dumps(keeps, indent=2))

    def _prune_keeps(self) -> None:
        """Forget the keeps of folders that are gone."""
        with self._keeps_lock:
            keeps = self._read_keeps()
            live = {k: v for k, v in keeps.items() if os.path.isdir(k)}
            if live != keeps:
                try:
                    self._write_keeps(live)
                except OSError as exc:
                    logger.warning("⚠️ worktree keeps not pruned: %s", exc)

    def keep(self, wid: str, mark: Optional[str]) -> None:
        """Hide the row until the tree changes."""
        with self._keeps_lock:
            entry = self._items.get(wid)
            if entry is None:
                raise NotListed(wid)
            row = entry[0]
            if not row["mark"]:
                raise Refused("This worktree can't be read, so a change in it could not be noticed.")
            if mark != row["mark"]:
                raise Refused("It changed since you looked. Read the row again.")
            self._write_keeps({**self._read_keeps(), row["key"]: row["mark"]})
            logger.info("ℹ️ worktree sweep: keeping %s", row["name"])

    # ------------------------------------------------------------ remove

    def start_removal(
        self, wid: str, mark: Optional[str], settings: Settings, cards: Callable[[], Cards],
        submit: Callable[..., Any],
    ) -> bool:
        """Remove ``wid`` in the background through ``submit``; ``False`` when it is already going.

        The check and the mark run under one lock, so a double tap starts one job.
        """
        entry = self._items.get(wid)
        if entry is None:
            raise NotListed(wid)
        with self._jobs_lock:
            if self._jobs.get(wid, {}).get("outcome") == "removing":
                return False
            self._jobs[wid] = {"outcome": "removing", "message": "Removing…"}
        logger.info("ℹ️ worktree sweep: removing %s in the background", entry[0]["name"])
        submit(self._run_removal, wid, entry[0]["name"], mark, settings, cards)
        return True

    def _run_removal(
        self, wid: str, name: str, mark: Optional[str], settings: Settings, cards: Callable[[], Cards],
    ) -> None:
        try:
            self.remove(wid, mark, settings, cards)
        except NotListed:
            outcome = {"outcome": "failed", "message": "That worktree is no longer on the list."}
        except Refused as exc:
            outcome = {"outcome": "kept", "message": str(exc)}
        except Exception as exc:  # noqa: BLE001 — a thread's failure must reach the row, not vanish
            logger.exception("❌ worktree sweep: removing %s failed", name)
            outcome = {"outcome": "failed", "message": f"Removal failed: {type(exc).__name__}. See the log."}
        else:
            with self._jobs_lock:
                self._jobs.pop(wid, None)
                self._last_removed = {"name": name, "message": f"Removed {name}."}
            return
        with self._jobs_lock:
            self._jobs[wid] = outcome

    def remove(
        self, wid: str, mark: Optional[str], settings: Settings, cards: Callable[[], Cards],
    ) -> None:
        """The owner's confirmed Remove, through fleet-config's safe teardown."""
        with self._work:
            entry = self._items.get(wid)
            if entry is None:
                raise NotListed(wid)
            row, path = entry
            if not row["can_remove"]:
                raise Refused("Not a <repo>-wt-* worktree; remove it by hand.")
            try:
                contract = self._load(settings.fleet_config_dir)
            except SweepUnavailable as exc:
                raise Refused(str(exc)) from exc
            now = self._facts(path)
            if now.mark != mark:
                self._items = {**self._items, wid: ({**row, **vars(now)}, path)}
                raise Refused("It changed since you looked. Read the row again.")
            held = contract.holder(path, cards())
            if held:
                raise Refused(held)
            code, reason = contract.remove_reasoned(path)
            if code != 0 or path.exists():
                logger.warning("⚠️ worktree sweep: %s not removed (exit %s): %s", row["name"], code, reason)
                raise Refused(_kept_text(code, reason))
            self._items = {k: v for k, v in self._items.items() if k != wid}
            logger.info(
                "✅ worktree sweep: removed %s on the owner's tap (changed files: %s)",
                row["name"], now.files,
            )

"""fleet-config's worktree sweep, loaded from its checkout.

The classification is ``skills/_lib/chief/chief_sweep.py`` and every removal is
``worktree_claim.remove_worktree`` (the junction-safe teardown). The launcher
reimplements neither and never deletes a worktree itself, so a missing or older
fleet-config is its own outcome, :class:`SweepUnavailable`, never an empty list.
"""

from __future__ import annotations

import contextlib
import io
import logging
import os
import re
from pathlib import Path
from types import ModuleType
from typing import Any, Dict, List, Optional, Sequence, Tuple

from src._fleet_contract import load_fleet_contract

logger = logging.getLogger(__name__)

#: A live session as the sweep reads it: ``session_id``, ``project_dir``, ``alive``.
Cards = Optional[Sequence[Dict[str, Any]]]

_NEEDED = {
    "chief/chief_sweep.py": (
        "scan", "classify_worktree", "apply_findings", "process_table", "github_pr_lookup",
        "live_dirs", "live_session_ids", "WORKTREE_RE", "WT_SEP", "FINISHED", "HAS_WORK", "UNKNOWN",
        "IN_USE", "state_rows", "active_issue", "dir_holders",
    ),
    "worktree_claim.py": ("remove_worktree",),
    "chief_managed.py": ("read_marks",),
}


_REFUSING = re.compile(r"^REFUSING:\s*", re.IGNORECASE)
_MAX_REASON = 240


def plain_reason(output: str) -> str:
    """The safe helper's own words for a refusal, trimmed for a toast; ``""`` when it said none.

    A refusal is a ``REFUSING: <path> -- <why>. Nothing was touched.`` line. Anything else
    (a survivor's holder note) is read from its last non-comment line.
    """
    lines = [ln.strip() for ln in output.splitlines() if ln.strip() and not ln.lstrip().startswith("#")]
    refusals = [ln for ln in lines if _REFUSING.match(ln)]
    text = _REFUSING.sub("", refusals[0]) if refusals else (lines[-1] if lines else "")
    if " -- " in text:
        text = text.split(" -- ", 1)[1]
    text = re.sub(r"\s*\(fleet-config#\d+\)", "", text)
    text = re.sub(r"\s*Nothing was touched\.?", "", text).strip()
    return text if len(text) <= _MAX_REASON else text[: _MAX_REASON - 1].rstrip() + "…"


class SweepUnavailable(Exception):
    """fleet-config cannot serve the sweep; its message is what the card says."""


def _load(fleet_config_dir: str, relative: str) -> ModuleType:
    path = Path(fleet_config_dir) / "skills" / "_lib" / relative
    if not path.is_file():
        raise SweepUnavailable("This fleet-config checkout has no worktree sweep.")
    alias = "launcher_sweep_" + path.stem
    try:
        module = load_fleet_contract(str(path.resolve()), alias, "worktree-sweep")
        for name in _NEEDED[relative]:
            getattr(module, name)
    except Exception as exc:  # a broken checkout must not become a 500
        logger.warning("⚠️ worktree sweep: cannot load %s: %s", path, exc)
        raise SweepUnavailable("This fleet-config is too old to sweep worktrees; update it.") from exc
    return module


class SweepContract:
    """The three fleet-config modules one pass or one removal needs."""

    def __init__(self, sweep: Any, claim: Any, managed: Any) -> None:
        self.sweep = sweep
        self._claim = claim
        self._managed = managed

    @classmethod
    def load(cls, fleet_config_dir: str) -> "SweepContract":
        if not str(fleet_config_dir or "").strip():
            raise SweepUnavailable("The fleet-config folder is not set in Settings.")
        return cls(
            _load(fleet_config_dir, "chief/chief_sweep.py"),
            _load(fleet_config_dir, "worktree_claim.py"),
            _load(fleet_config_dir, "chief_managed.py"),
        )

    def _lookups(self, cards: Cards) -> Dict[str, Any]:
        """The live facts the classifier takes; each is ``None`` when unread."""
        sweep = self.sweep
        dirs: Optional[List[str]] = None
        if cards is not None:
            # The fleet root is junctioned between drives, and the classifier
            # compares a session's folder by spelling.
            dirs = [
                os.path.normcase(os.path.abspath(spelling))
                for cwd in sweep.live_dirs(cards)
                for spelling in sweep.dir_holders.equivalent_spellings(cwd)
            ]
        markers, markers_error = sweep.state_rows.read_rows_checked(sweep.active_issue.state_file())
        managed, managed_error = self._managed.read_marks()
        for error in filter(None, (markers_error, managed_error)):
            logger.warning("⚠️ worktree sweep: %s; removable verdicts are unknown", error)
        return {
            "dirs": dirs,
            "markers": markers,
            "session_ids": None if cards is None else sweep.live_session_ids(cards),
            "processes": sweep.process_table(),
            "pr_lookup": sweep.github_pr_lookup,
            "managed": managed,
        }

    def scan(self, root: Path, cards: Cards) -> List[Any]:
        """The read pass: one finding per worktree under ``root``."""
        return list(self.sweep.scan(root, **self._lookups(cards)))

    def remove_finished(self, findings: Sequence[Any]) -> List[Any]:
        """Apply fleet-config's removal to the ``finished`` findings only."""
        finished = [f for f in findings if f.cls == self.sweep.FINISHED]
        self.sweep.apply_findings(finished, self.remove)
        return finished

    def holder(self, path: Path, cards: Cards) -> Optional[str]:
        """Why ``path`` may not be removed now, or ``None`` when nothing holds it."""
        lookups = self._lookups(cards)
        if any(lookups[key] is None for key in ("dirs", "markers", "processes", "managed")):
            return "Can't tell whether it is in use right now."
        found = self.sweep.classify_worktree(path, **lookups)
        # A marker of unproven liveness ends the classifier before it looks at
        # sessions and processes, so they are asked again without the markers.
        bare = self.sweep.classify_worktree(path, **{**lookups, "markers": {}})
        for finding in (found, bare):
            if finding.cls == self.sweep.IN_USE:
                return f"In use: {finding.evidence}"
        if found.cls == self.sweep.UNKNOWN and bare.cls != self.sweep.UNKNOWN:
            return f"Can't tell whether it is in use: {found.evidence}"
        return None

    def remove(self, path: Path) -> int:
        """fleet-config's safe teardown; 0 only when the tree went."""
        return int(self._claim.remove_worktree(Path(path)))

    def remove_reasoned(self, path: Path) -> Tuple[int, str]:
        """:meth:`remove` plus the helper's own reason, read from what it prints.

        The helper reports a refusal on stdout/stderr and returns only a code, so both
        are captured while it runs. The swap is process-wide; a removal runs alone on the
        sweep pool and the helper prints nothing else.
        """
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = int(self._claim.remove_worktree(Path(path)))
        return code, plain_reason(err.getvalue() + "\n" + out.getvalue())

    def removable(self, name: str) -> bool:
        """The safe helper's own name rule, ``<repo>-wt-<anything>``."""
        repo, separator, tail = name.rpartition(self.sweep.WT_SEP)
        return bool(repo and separator and tail)

    def parse_name(self, name: str) -> Tuple[Optional[str], Optional[int]]:
        """``(repo, issue)`` from a ``<repo>-wt-<N>`` folder name, else ``(None, None)``."""
        match = self.sweep.WORKTREE_RE.match(name)
        if not match:
            return None, None
        return match.group("repo"), int(match.group("number"))

"""Whether a repo may be moved now: a clean checkout on its base branch with no session mid-turn in it.

Each check that cannot establish its fact skips the repo with that reason: an unreadable
branch, an unlisted session roster, a session whose turn state is unknown or no process
table is never read as "idle" or "nothing there".

A served app never stops a move. For a package the running app imports, the Python processes
started from the checkout are named so the run can offer a restart; a package only the gate
reads is not looked for at all. A process counts when its working folder or its program sits
inside the checkout. On macOS a framework Python re-runs itself from the framework folder, so
its program path leaves the checkout; its working folder still names it.
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence

from src.board.cards import card_status
from src.scanner import git_status

try:
    import psutil  # type: ignore
except ImportError:  # pragma: no cover - psutil is a declared dependency
    psutil = None  # type: ignore

logger = logging.getLogger(__name__)

#: Board states of a turn that ended with nothing running and nothing pending on screen.
IDLE_STATES = card_status.QUIT_SAFE | {card_status.AWAITING_INPUT}


@dataclass(frozen=True)
class ProcessRow:
    pid: int
    name: str
    cwd: str  # empty when it could not be read
    exe: str  # empty when it could not be read
    started: float = 0.0  # epoch seconds; 0 when it could not be read


def process_rows() -> Optional[List[ProcessRow]]:
    """Every process this user can read, or None when there is no process table to read."""
    if psutil is None:
        return None
    rows: List[ProcessRow] = []
    me = os.getpid()
    for proc in psutil.process_iter(["pid", "name", "exe", "cwd", "create_time"]):
        info = proc.info
        if info.get("pid") == me:
            continue
        rows.append(ProcessRow(int(info.get("pid") or 0), str(info.get("name") or ""),
                               str(info.get("cwd") or ""), str(info.get("exe") or ""),
                               float(info.get("create_time") or 0.0)))
    return rows


def _inside(path: str, root: Path) -> bool:
    if not path:
        return False
    try:
        Path(path).resolve().relative_to(root)
        return True
    except (ValueError, OSError):
        return False


def served_from(root: Path, rows: Sequence[ProcessRow]) -> List[ProcessRow]:
    """The processes whose working folder or program is inside ``root``."""
    base = root.resolve()
    return [r for r in rows if _inside(r.cwd, base) or _inside(r.exe, base)]


def sessions_in(root: Path, sessions: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """The live sessions whose project folder is ``root`` or inside it."""
    base = root.resolve()
    return [s for s in sessions if _inside(str(s.get("project_dir") or ""), base)]


def busy(root: Path, sessions: Optional[Sequence[Dict[str, Any]]]) -> Optional[str]:
    """Why a session keeps ``root`` from being moved now, or None when every session in it is idle."""
    if sessions is None:
        return "the live sessions could not be listed, so a session in it cannot be ruled out"
    states = [str(s.get("turn_status") or card_status.UNKNOWN) for s in sessions_in(root, sessions)
              if s.get("alive", True)]
    if card_status.UNKNOWN in states:
        return "a session is open in it and its turn state could not be read; try again"
    if any(state not in IDLE_STATES for state in states):
        return "busy: a session in it is mid-turn; try again when it is done"
    return None


@dataclass(frozen=True)
class Verdict:
    skip: str = ""  # why the repo is not moved; empty when it may be
    served: str = ""  # the Python processes a runtime move leaves on the old version, by name


def check(
    root: Path,
    base: str,
    sessions: Optional[Sequence[Dict[str, Any]]],
    processes: Callable[[], Optional[List[ProcessRow]]] = process_rows,
    *,
    runtime: bool,
) -> Verdict:
    """Whether ``root`` may be moved. ``base`` empty: the repo's default branch. ``runtime``: see ``Package``."""
    status = git_status(root)
    if not status.is_git:
        return Verdict("not a git checkout that could be read")
    want = base or status.default_branch
    if not want:
        return Verdict("its default branch could not be read")
    if status.branch != want:
        return Verdict(f"it is on {status.branch or 'a detached HEAD'}, not {want}")
    if status.dirty:
        return Verdict("it has uncommitted changes")
    why = busy(root, sessions)
    if why:
        return Verdict(why)
    if not runtime:
        return Verdict()
    rows = processes()
    if rows is None:
        return Verdict("the running processes could not be read, so an app served from it cannot be ruled out")
    # A session's own CLI also works from the checkout; only Python holds a Python package.
    served = [r for r in served_from(root, rows) if r.name.lower().startswith("python")]
    return Verdict(served=", ".join(sorted({r.name for r in served})))

"""One package sync run: every chosen repo in turn, counted in a :class:`RunProgress`, journalled.

Before each repo the package source's tags are read again. A source that does not answer (the
network dropped, or this computer cannot reach it) is not asked again in the run: that repo and
every later one that reads the same source are reported unknown, not run. Repos on another source
go on. A repo that pins a version newer than every release is reported unknown, never moved back.
After each repo of a sync (not a revert) the update bot's pull requests it has moved past are closed
(:mod:`src.package_sync.superseded`). When nothing ran after it, the run stopped early and its ``error`` says why, so a partial
run reads as partial, never as done.
"""

from __future__ import annotations

import logging
from functools import partial
from pathlib import Path
from typing import Dict, List, Optional, Sequence

from src.package_sync import journal
from src.package_sync.move import FAILED, UNKNOWN, Context, Result, move
from src.package_sync.pins import SourceError, released_versions, version
from src.package_sync.repos import PinnedRepo
from src.package_sync.superseded import close_superseded
from src.package_sync.waits import Item, as_they_go_idle
from src.progress.run_tracker import RunProgress

logger = logging.getLogger(__name__)


def _label(row: PinnedRepo, goal: Optional[str]) -> str:
    """The repo, the package and its versions, as every line of the page names a move."""
    moves = f"{row.pinned}\u00a0\u2192\u00a0{goal}" if goal and goal != row.pinned else row.pinned
    return f"{row.name}\u00a0\u00b7 {row.package.name}\u00a0\u00b7 {moves}"


def _record(progress: RunProgress, res: Result, target: Optional[str], ctx: Context) -> Dict[str, object]:
    # A later run can carry this result along, so it names its own run and whether its target was chosen.
    out = {**res.to_dict(), "run": ctx.run, "chosen": target is not None}
    journal.append({"repo": res.repo, **{k: v for k, v in out.items() if k not in ("id", "fix_prompt")}},
                   ctx.journal_file)
    progress.record(out)
    return out


def _not_run(row: PinnedRepo, target: Optional[str], why: str) -> Result:
    return Result(row.id, row.name, row.package.name, row.pinned, target or "", UNKNOWN, f"not run: {why}",
                  next_step="check that this computer can reach the package source, then press Update again")


def _move_to(row: PinnedRepo, target: Optional[str], versions: List[str], ctx: Context) -> Result:
    """Move ``row`` to ``target``, or to the latest release when it is None."""
    goal = target or versions[-1]
    if target is None and version(row.pinned) > version(goal):
        return Result(row.id, row.name, row.package.name, row.pinned, goal, UNKNOWN,
                      "not moved: its version is newer than every release",
                      next_step=f"release {row.pinned} at the package source, or correct the pin by hand")
    try:
        return move(row, goal, versions, ctx)
    except Exception as exc:  # noqa: BLE001 -- one repo must not lose the report of the others
        logger.exception("❌ package sync: %s stopped", row.name)
        return Result(row.id, row.name, row.package.name, row.pinned, goal, FAILED, f"{type(exc).__name__}: {exc}")


def _close_superseded(row: PinnedRepo, res: Result, ctx: Context) -> None:
    """Close the bot PRs the repo has moved past and say so on its result, whatever the move's own outcome."""
    try:
        res.prs = close_superseded(row, ctx.github_owner)
    except Exception as exc:  # noqa: BLE001 -- the move's own result must survive this
        logger.exception("❌ package sync: %s: closing superseded PRs stopped", row.name)
        res.prs = [{"number": None, "state": UNKNOWN,
                    "note": f"whether the update bot has a superseded PR is unknown ({type(exc).__name__}: {exc})"}]
    res.reason = "; ".join([res.reason, *(pr["note"] for pr in res.prs)])


def run_all(items: Sequence[Item], ctx: Context, progress: RunProgress, cwd: Path, *,
            wait_idle: bool = False) -> List[Dict[str, object]]:
    """Move each item in order; ``progress`` must already be begun. Ends the progress itself.

    ``wait_idle`` takes the items as their sessions end, for a bounded time, instead of skipping a busy one at once.
    """
    results: List[Dict[str, object]] = []
    dead: Dict[str, str] = {}  # a source that did not answer -> why
    first_dead: Optional[str] = None
    went_on = False  # a repo ran after that: the run did not stop early
    try:
        order = as_they_go_idle(items, ctx.sessions, lambda item: progress.started(
            _label(*item), "waiting for the session in it to finish")) if wait_idle else items
        for row, target in order:
            progress.started(_label(row, target))
            if row.source not in dead:
                try:
                    versions = released_versions(row.package, row.source, cwd)
                except SourceError as exc:
                    dead[row.source] = str(exc)
                    logger.warning("⚠️ package sync: run %s: no release list for %s (%s)", ctx.run, row.name, exc)
            if row.source in dead:
                first_dead = first_dead or dead[row.source]
                results.append(_record(progress, _not_run(row, target, dead[row.source]), target, ctx))
                continue
            went_on = first_dead is not None
            if not versions:
                res = Result(row.id, row.name, row.package.name, row.pinned, target or "", FAILED,
                             "the package source lists no release")
                results.append(_record(progress, res, target, ctx))
                continue
            label = _label(row, target or versions[-1])
            ctx.say = partial(progress.started, label)
            ctx.say("")
            res = _move_to(row, target, versions, ctx)
            if target is None:
                ctx.say("closing superseded pull requests")
                _close_superseded(row, res, ctx)
            results.append(_record(progress, res, target, ctx))
    except BaseException as exc:  # the progress must end, or a poller waits on it for ever
        progress.finish(f"{type(exc).__name__}: {exc}")
        raise
    progress.finish(f"{first_dead}; the run stopped here" if first_dead and not went_on else None)
    return results

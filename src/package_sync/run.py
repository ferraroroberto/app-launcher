"""One package sync run: every chosen repo in turn, counted in a :class:`RunProgress`, journalled.

Before each repo the package source's tags are read again. A source that does not answer (the
network dropped, or this computer cannot reach it) is not asked again in the run: that repo and
every later one that reads the same source are reported unknown, not run. Repos on another source
go on. When nothing ran after it, the run stopped early and its ``error`` says why, so a partial
run reads as partial, never as done.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

from src.package_sync import journal
from src.package_sync.move import FAILED, UNKNOWN, Context, Result, move
from src.package_sync.pins import SourceError, released_versions
from src.package_sync.repos import PinnedRepo
from src.progress.run_tracker import RunProgress

logger = logging.getLogger(__name__)

#: A row to move and its target; None targets the latest release.
Item = Tuple[PinnedRepo, Optional[str]]


def _record(progress: RunProgress, res: Result, ctx: Context) -> Dict[str, object]:
    out = res.to_dict()
    journal.append({"run": ctx.run, "repo": res.repo, **{k: v for k, v in out.items() if k != "id"}},
                   ctx.journal_file)
    progress.record(out)
    return out


def _not_run(row: PinnedRepo, target: Optional[str], why: str) -> Result:
    return Result(row.id, row.name, row.package.name, row.pinned, target or "", UNKNOWN, f"not run: {why}")


def run_all(items: Sequence[Item], ctx: Context, progress: RunProgress, cwd: Path) -> List[Dict[str, object]]:
    """Move each item in order; ``progress`` must already be begun. Ends the progress itself."""
    results: List[Dict[str, object]] = []
    dead: Dict[str, str] = {}  # a source that did not answer -> why
    first_dead: Optional[str] = None
    went_on = False  # a repo ran after that: the run did not stop early
    try:
        for row, target in items:
            progress.started(row.name)
            if row.source not in dead:
                try:
                    versions = released_versions(row.package, row.source, cwd)
                except SourceError as exc:
                    dead[row.source] = str(exc)
                    logger.warning("⚠️ package sync: run %s: no release list for %s (%s)", ctx.run, row.name, exc)
            if row.source in dead:
                first_dead = first_dead or dead[row.source]
                results.append(_record(progress, _not_run(row, target, dead[row.source]), ctx))
                continue
            went_on = first_dead is not None
            if not versions:
                res = Result(row.id, row.name, row.package.name, row.pinned, target or "", FAILED,
                             "the package source lists no release")
                results.append(_record(progress, res, ctx))
                continue
            try:
                res = move(row, target or versions[-1], versions, ctx)
            except Exception as exc:  # noqa: BLE001 -- one repo must not lose the report of the others
                logger.exception("❌ package sync: %s stopped", row.name)
                res = Result(row.id, row.name, row.package.name, row.pinned, target or versions[-1], FAILED,
                             f"{type(exc).__name__}: {exc}")
            results.append(_record(progress, res, ctx))
    except BaseException as exc:  # the progress must end, or a poller waits on it for ever
        progress.finish(f"{type(exc).__name__}: {exc}")
        raise
    progress.finish(f"{first_dead}; the run stopped here" if first_dead and not went_on else None)
    return results

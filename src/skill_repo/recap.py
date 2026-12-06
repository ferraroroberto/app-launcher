"""The weekly-recap tile's facts: where the ``_recap`` skill keeps its ledger and drafts, and how stale it is.

``_recap`` is an infra skill; its underscore prefix makes the scanner skip it, so
the tile reads it directly. The ledger is rewritten only when the owner promotes
a recap in review, so its mtime is "when the memory was last curated": the
staleness clock. Headless drafts awaiting review land in ``proposals/``.
"""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any, Dict, Optional

from src.skill_repo.roots import SkillRepo
from src.skill_repo.stat_cache import DirListingCache

RECAP_SKILL = "_recap"
# Both paths are inside the ``_recap`` skill folder.
LEDGER_REL = ("memory", "ledger.json")
PROPOSALS_REL = "proposals"
# Staleness thresholds in days: amber past DUE, red past OVERDUE.
DUE_DAYS = 7
OVERDUE_DAYS = 14

# The tile polls the status; the proposals folder changes once a week.
_proposals_cache = DirListingCache()


def staleness(age_days: Optional[float]) -> str:
    """Map a ledger age in days to a badge state.

    ``never`` (no ledger yet) → ``fresh`` (≤7d) → ``due`` (>7d, amber) →
    ``overdue`` (>14d, red). The boundaries are inclusive of the lower band:
    exactly 7.0 days is still ``fresh``, just over is ``due``.
    """
    if age_days is None:
        return "never"
    if age_days > OVERDUE_DAYS:
        return "overdue"
    if age_days > DUE_DAYS:
        return "due"
    return "fresh"


def recap_dir(repo: SkillRepo) -> Optional[Path]:
    """The ``_recap`` skill folder, from the highest-precedence engine root that has one."""
    return next((d for d in (root / RECAP_SKILL for root in repo.skills_dirs()) if d.is_dir()), None)


def recap_status(repo: SkillRepo) -> Dict[str, Any]:
    """The payload of a recap-status route: ledger age, badge state, a pending draft.

    Read-only: one ``stat`` of the ledger and a cached glob of the proposals
    folder, both inside the engine. ``available`` is ``False`` when the checkout
    has no skills folder, so the tile hides exactly like the skills list.
    """
    home = recap_dir(repo)
    age_days: Optional[float] = None
    ledger_exists = False
    try:
        ledger = home.joinpath(*LEDGER_REL) if home else None
        if ledger and ledger.is_file():
            ledger_exists = True
            age_days = max(0.0, (time.time() - ledger.stat().st_mtime) / 86400.0)
    except OSError:
        pass

    proposal_name: Optional[str] = None
    try:
        pdir = home / PROPOSALS_REL if home else None
        if pdir and pdir.is_dir():
            names = _proposals_cache.get(
                pdir, "*.md", lambda: sorted((p.name for p in pdir.glob("*.md")), reverse=True)
            )
            proposal_name = names[0] if names else None
    except OSError:
        pass

    return {
        "available": bool(repo.skills_dirs()),
        "ledger_exists": ledger_exists,
        "age_days": None if age_days is None else round(age_days, 1),
        "staleness": staleness(age_days),
        "proposal_pending": proposal_name is not None,
        "proposal_name": proposal_name,
    }

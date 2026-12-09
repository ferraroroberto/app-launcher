"""Where each Life OS skill really lives: the engine checkout or a skill pack.

The engine (``life_os_dir``) keeps its own skills under ``.claude/skills``;
each folder in ``life_os_packs`` is a skill pack holding more skills under its
own ``.claude/skills``, read at its real path. The roots, the path jail and the
page-path shape are :class:`src.skill_repo.roots.SkillRepo`'s and the skill scan
is :func:`src.skill_repo.skills.scan_skills`'s; this adds the two things that
need the app: reading the webapp config and merging the packs' skills.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any, Dict, List, Optional

from src.skill_repo.roots import SkillRepo, log_once
from src.skill_repo.roots import skill_file as _skill_file
from src.skill_repo.skills import Skill, scan_skills

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class LifeOsLayout(SkillRepo):
    """The engine checkout plus the usable skill packs, from the webapp config."""

    @classmethod
    def from_config(cls, cfg: Any) -> "LifeOsLayout":
        repo = SkillRepo.from_folders(cfg.life_os_dir, [str(p) for p in (cfg.life_os_packs or [])])
        return cls(engine=repo.engine, packs=repo.packs, pack_report=repo.pack_report)

    def skills(self) -> List[Skill]:
        """Engine skills plus every pack's, by display name; a pack's id wins."""
        by_id: Dict[str, Skill] = {}
        if self.skills_dirs():
            by_id = {s.id: s for s in scan_skills(self.engine, self.skill_subdirs)}
        for pack in self.packs:
            for skill in scan_skills(pack, self.skill_subdirs):
                if skill.id in by_id:
                    log_once(("override", skill.id, str(pack)), logging.INFO,
                             f"ℹ️ Life OS skill {skill.id}: the pack {pack} wins over "
                             f"{by_id[skill.id].skill_dir}")
                by_id[skill.id] = skill
        return sorted(by_id.values(), key=lambda s: s.name.lower())

    def skill(self, skill_id: str) -> Optional[Skill]:
        return next((s for s in self.skills() if s.id == skill_id), None)


def skill_file(skill: Skill, *parts: str):
    """A path inside ``skill``'s own folder, or ``None`` when a link lies on the way."""
    return _skill_file(skill.skill_dir, *parts)

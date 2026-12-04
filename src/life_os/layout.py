"""Where each Life OS skill really lives: the engine checkout or a skill pack.

The engine (``life_os_dir``) keeps its own skills under ``.claude/skills``;
each folder in ``life_os_packs`` is a skill pack holding more skills under its
own ``.claude/skills``, read at its real path. A link the engine keeps to a
pack skill is never read: the pack is the skill's home.

The shared ``identity/`` has one home too (:meth:`LifeOsLayout.identity_home`):
a pack's wins over the engine's, and a linked ``identity/`` is never read.

The page addresses every file by one path shape, relative to the engine:
``.claude/skills/<id>/…`` for a skill's files, ``identity/…`` for the shared
identity and the like for the engine's own. :meth:`LifeOsLayout.resolve` turns
that path into the real file and is the jail for every Life OS route: a path
resolves only inside the engine or a configured pack, never through ``..``, an
absolute path or a link out. :meth:`LifeOsLayout.rel` is its inverse.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path, PurePath
from typing import Any, Dict, List, Optional, Tuple

from src.life_os.links import is_link
from src.scanner import Skill, scan_skills, skills_dir_for

logger = logging.getLogger(__name__)

# The marker file that makes a folder a skill pack.
PACK_MARKER = "skill-pack.toml"
SKILLS_REL = (".claude", "skills")
IDENTITY_DIR = "identity"

# Each pack problem and id override is logged once per process, not per poll.
_logged: set = set()


def _log_once(key: tuple, level: int, message: str) -> None:
    if key in _logged:
        return
    _logged.add(key)
    logger.log(level, message)


def _within(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
    except ValueError:
        return False
    return True


def _resolved(path: Path) -> Optional[Path]:
    try:
        return path.resolve()
    except (OSError, ValueError):
        return None


def pack_status(folder: str) -> Dict[str, str]:
    """``{"path", "state", "reason"}`` for one configured pack folder.

    ``state`` is ``ok`` or ``unknown``; an unusable pack is never treated as a
    pack with no skills, so the page and the log can say why it is missing.
    """
    path = Path(folder).expanduser()
    if not str(folder).strip() or not path.is_absolute():
        reason = "not an absolute folder path"
    elif not path.is_dir():
        reason = "folder not found"
    elif not (path / PACK_MARKER).is_file():
        reason = f"no {PACK_MARKER} in the folder"
    elif not skills_dir_for(path).is_dir():
        reason = "no .claude/skills folder in the pack"
    else:
        return {"path": str(folder), "state": "ok", "reason": ""}
    _log_once(("pack", str(folder), reason), logging.WARNING,
              f"⚠️ Life OS skill pack unknown: {folder} ({reason})")
    return {"path": str(folder), "state": "unknown", "reason": reason}


@dataclass(frozen=True)
class LifeOsLayout:
    """The engine checkout plus the usable skill packs, from the webapp config."""

    engine: Path
    packs: Tuple[Path, ...] = ()
    pack_report: Tuple[Dict[str, str], ...] = ()

    @classmethod
    def from_config(cls, cfg: Any) -> "LifeOsLayout":
        report = tuple(pack_status(str(p)) for p in (cfg.life_os_packs or []))
        packs = tuple(Path(r["path"]).expanduser() for r in report if r["state"] == "ok")
        return cls(engine=Path(cfg.life_os_dir), packs=packs, pack_report=report)

    def available(self) -> bool:
        """True when the engine or a pack has a skills folder to list."""
        return skills_dir_for(self.engine).is_dir() or bool(self.packs)

    def skills(self) -> List[Skill]:
        """Engine skills plus every pack's, by display name; a pack's id wins."""
        by_id: Dict[str, Skill] = {}
        if skills_dir_for(self.engine).is_dir():
            by_id = {s.id: s for s in scan_skills(self.engine)}
        for pack in self.packs:
            for skill in scan_skills(pack):
                if skill.id in by_id:
                    _log_once(("override", skill.id, str(pack)), logging.INFO,
                              f"ℹ️ Life OS skill {skill.id}: the pack {pack} wins over "
                              f"{by_id[skill.id].skill_dir}")
                by_id[skill.id] = skill
        return sorted(by_id.values(), key=lambda s: s.name.lower())

    def skill(self, skill_id: str) -> Optional[Skill]:
        return next((s for s in self.skills() if s.id == skill_id), None)

    def identity_home(self) -> Optional[Path]:
        """The real ``identity/`` folder, or ``None`` when no root holds one.

        One folder, never a merge: the last listed pack that holds one wins, as
        its skills do, else the engine's. A linked ``identity/`` is skipped.
        """
        for folder in (*reversed(self.packs), self.engine):
            root = _resolved(folder)
            if root is None:
                continue
            home = root / IDENTITY_DIR
            if is_link(home):
                _log_once(("identity-link", str(home)), logging.INFO,
                          f"ℹ️ Life OS identity folder {home} is a link, not read")
            elif home.is_dir():
                return home
        return None

    def _homes(self) -> List[Tuple[Path, Path]]:
        """``(skills folder, root)`` per pack, resolved, in the order a pack wins."""
        out = []
        for pack in reversed(self.packs):
            root = _resolved(pack)
            if root is not None:
                out.append((root.joinpath(*SKILLS_REL), root))
        return out

    def resolve(self, rel: str) -> Optional[Path]:
        """The real path for a page path, or ``None`` when it leaves every allowed root."""
        if not rel:
            return None
        pure = PurePath(rel.replace("\\", "/"))
        if pure.is_absolute() or pure.drive or pure.root or ".." in pure.parts:
            return None
        parts = pure.parts
        # Case-folded: Windows and macOS would open ``Identity/`` as the same folder.
        if parts and parts[0].lower() == IDENTITY_DIR:
            home = self.identity_home()
            return None if home is None else _unlinked(home.joinpath(*parts[1:]))
        if parts[:2] == SKILLS_REL and len(parts) >= 3:
            for skills_root, root in self._homes():
                home = skills_root / parts[2]
                if home.is_dir():
                    return _jailed(home.joinpath(*parts[3:]), root)
        root = _resolved(self.engine)
        return _jailed(root.joinpath(*parts), root) if root is not None else None

    def rel(self, path: Path) -> str:
        """The page path for a real file, or ``""`` when it is in no allowed root.

        Native separators, as every stored page path (relay threads included) has them.
        """
        real = _resolved(path)
        if real is None:
            return ""
        for skills_root, _root in self._homes():
            if _within(real, skills_root):
                return str(Path(*SKILLS_REL, real.relative_to(skills_root)))
        identity = self.identity_home()
        if identity is not None and _within(real, identity):
            return str(Path(IDENTITY_DIR, real.relative_to(identity)))
        engine = _resolved(self.engine)
        if engine is not None and _within(real, engine):
            found = real.relative_to(engine)
            # An engine identity file a pack's folder shadows has no page path.
            if found.parts and found.parts[0].lower() == IDENTITY_DIR:
                return ""
            return str(found)
        return ""


def _jailed(candidate: Path, root: Path) -> Optional[Path]:
    real = _resolved(candidate)
    return real if real is not None and _within(real, root) else None


def _unlinked(expected: Path) -> Optional[Path]:
    """``expected`` (under a resolved folder), or ``None`` when a link lies on the way."""
    return expected if _resolved(expected) == expected else None


def skill_file(skill: Skill, *parts: str) -> Optional[Path]:
    """A path inside ``skill``'s own folder, or ``None`` when a link lies on the way."""
    home = _resolved(skill.skill_dir)
    if home is None:
        return None
    return _unlinked(home.joinpath(*parts))

"""Where a skill repo's skills really live, and the jail every file route resolves through.

A :class:`SkillRepo` is the one config record: the ``engine`` checkout, the
``packs`` that hold more skills, the ``skill_subdirs`` each keeps skills under
(highest precedence first) and the shared ``identity_dir``. A link a checkout
keeps to a pack skill is never read: the pack is the skill's home.

The page addresses every file by one path shape, relative to the engine:
``<skill subdir>/<id>/…`` for a skill's files, ``identity/…`` for the shared
identity and the like for the engine's own. :meth:`SkillRepo.resolve` turns that
path into the real file and is the jail: a path resolves only inside the engine
or a configured pack, never through ``..``, an absolute path or a link out.
:meth:`SkillRepo.rel` is its inverse.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path, PurePath, PureWindowsPath
from typing import Dict, List, Optional, Sequence, Tuple

from src.skill_repo.links import is_link

logger = logging.getLogger(__name__)

# The marker file that makes a folder a skill pack.
PACK_MARKER = "skill-pack.toml"
IDENTITY_DIR = "identity"
CLAUDE_SKILLS: Tuple[str, ...] = (".claude", "skills")
SkillSubdirs = Tuple[Tuple[str, ...], ...]

# Each pack problem and id override is logged once per process, not per poll.
_logged: set = set()


def log_once(key: tuple, level: int, message: str) -> None:
    if key in _logged:
        return
    _logged.add(key)
    logger.log(level, message)


def within(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
    except ValueError:
        return False
    return True


def resolved(path: Path) -> Optional[Path]:
    try:
        return path.resolve()
    except (OSError, ValueError):
        return None


def skill_roots(checkout: Path, subdirs: SkillSubdirs = (CLAUDE_SKILLS,)) -> List[Path]:
    """The skills folders ``checkout`` has, highest precedence first."""
    return [d for d in (checkout.joinpath(*sub) for sub in subdirs) if d.is_dir()]


def pack_status(folder: str, subdirs: SkillSubdirs = (CLAUDE_SKILLS,)) -> Dict[str, str]:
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
    elif not skill_roots(path, subdirs):
        reason = "no .claude/skills folder in the pack"
    else:
        return {"path": str(folder), "state": "ok", "reason": ""}
    log_once(("pack", str(folder), reason), logging.WARNING,
             f"⚠️ skill pack unknown: {folder} ({reason})")
    return {"path": str(folder), "state": "unknown", "reason": reason}


def _jailed(candidate: Path, root: Path) -> Optional[Path]:
    real = resolved(candidate)
    return real if real is not None and within(real, root) else None


def _unlinked(expected: Path) -> Optional[Path]:
    """``expected`` (under a resolved folder), or ``None`` when a link lies on the way."""
    return expected if resolved(expected) == expected else None


@dataclass(frozen=True)
class SkillRepo:
    """The engine checkout plus the usable skill packs: the one config record."""

    engine: Path
    packs: Tuple[Path, ...] = ()
    pack_report: Tuple[Dict[str, str], ...] = ()
    skill_subdirs: SkillSubdirs = (CLAUDE_SKILLS,)

    @classmethod
    def from_folders(
        cls, engine: str, packs: Sequence[str] = (), skill_subdirs: SkillSubdirs = (CLAUDE_SKILLS,),
    ) -> "SkillRepo":
        report = tuple(pack_status(str(p), skill_subdirs) for p in packs)
        usable = tuple(Path(r["path"]).expanduser() for r in report if r["state"] == "ok")
        return cls(engine=Path(engine), packs=usable, pack_report=report, skill_subdirs=skill_subdirs)

    def skills_dirs(self) -> List[Path]:
        """The engine's skills folders, highest precedence first."""
        return skill_roots(self.engine, self.skill_subdirs)

    def available(self) -> bool:
        """True when the engine or a pack has a skills folder to list."""
        return bool(self.skills_dirs()) or bool(self.packs)

    def identity_home(self) -> Optional[Path]:
        """The real ``identity/`` folder, or ``None`` when no root holds one.

        One folder, never a merge: the last listed pack that holds one wins, as
        its skills do, else the engine's. A linked ``identity/`` is skipped.
        """
        for folder in (*reversed(self.packs), self.engine):
            root = resolved(folder)
            if root is None:
                continue
            home = root / IDENTITY_DIR
            if is_link(home):
                log_once(("identity-link", str(home)), logging.INFO,
                         f"ℹ️ identity folder {home} is a link, not read")
            elif home.is_dir():
                return home
        return None

    def _homes(self) -> List[Tuple[Path, Tuple[str, ...], Path]]:
        """``(skills folder, its subdir parts, root)`` per pack, resolved, in the order a pack wins."""
        out = []
        for pack in reversed(self.packs):
            root = resolved(pack)
            if root is None:
                continue
            for sub in self.skill_subdirs:
                out.append((root.joinpath(*sub), sub, root))
        return out

    def resolve(self, rel: str) -> Optional[Path]:
        """The real path for a page path, or ``None`` when it leaves every allowed root."""
        if not rel:
            return None
        flat = rel.replace("\\", "/")
        pure = PurePath(flat)
        # A drive prefix is refused on every platform: POSIX reads ``C:/x`` as a
        # relative name, so only the Windows flavour sees the drive there.
        if (pure.is_absolute() or pure.drive or pure.root or PureWindowsPath(flat).drive
                or ".." in pure.parts):
            return None
        parts = pure.parts
        # Case-folded: Windows and macOS would open ``Identity/`` as the same folder.
        if parts and parts[0].lower() == IDENTITY_DIR:
            home = self.identity_home()
            return None if home is None else _unlinked(home.joinpath(*parts[1:]))
        for skills_root, sub, root in self._homes():
            if parts[:len(sub)] == sub and len(parts) > len(sub):
                home = skills_root / parts[len(sub)]
                if home.is_dir():
                    return _jailed(home.joinpath(*parts[len(sub) + 1:]), root)
        root = resolved(self.engine)
        return _jailed(root.joinpath(*parts), root) if root is not None else None

    def rel(self, path: Path) -> str:
        """The page path for a real file, or ``""`` when it is in no allowed root.

        Native separators, as every stored page path (relay threads included) has them.
        """
        real = resolved(path)
        if real is None:
            return ""
        for skills_root, sub, _root in self._homes():
            if within(real, skills_root):
                return str(Path(*sub, real.relative_to(skills_root)))
        identity = self.identity_home()
        if identity is not None and within(real, identity):
            return str(Path(IDENTITY_DIR, real.relative_to(identity)))
        engine = resolved(self.engine)
        if engine is not None and within(real, engine):
            found = real.relative_to(engine)
            # An engine identity file a pack's folder shadows has no page path.
            if found.parts and found.parts[0].lower() == IDENTITY_DIR:
                return ""
            return str(found)
        return ""

    def is_conversation_file(self, path: Path) -> bool:
        """True only for a real log under ``<skills folder>/<skill>/conversations/``.

        The delete/rename guard: source files, other private dirs and files
        outside any skill are rejected, and so is the ``.gitkeep`` placeholder
        that keeps an empty ``conversations/`` tracked in git.
        """
        if path.name == ".gitkeep":
            return False
        parts = Path(self.rel(path)).parts
        return any(
            len(parts) >= len(sub) + 3 and parts[:len(sub)] == sub and parts[len(sub) + 1] == "conversations"
            for sub in self.skill_subdirs
        )


def skill_file(skill_dir: Path, *parts: str) -> Optional[Path]:
    """A path inside a skill's own folder, or ``None`` when a link lies on the way."""
    home = resolved(skill_dir)
    if home is None:
        return None
    return _unlinked(home.joinpath(*parts))

"""The skill scan every launcher shares: which folders under a checkout are skills, and what each one says.

A skill is a direct child folder of one of the checkout's skill roots
(``SkillRepo.skill_subdirs``, highest precedence first). ``SKILL.md``
frontmatter supplies the slash-command ``name``, the ``description`` and an
optional ``icon``; each falls back to the folder name or ``description.md``.

A launcher keeps what is its own (the launch route, its listing cache and the
merge over skill packs) outside this module and reads the rows from here.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from pathlib import Path
from typing import List, Set

import yaml

from src.skill_repo.links import is_link
from src.skill_repo.roots import CLAUDE_SKILLS, SkillSubdirs, log_once, skill_roots

logger = logging.getLogger(__name__)

# A skill's slash-command / folder name must be a safe slug: it is interpolated
# into the launch command line (`claude … /<name>`), so any value that isn't a
# bare kebab token is rejected outright rather than quoted. Directory names are
# inherently filesystem-safe; this also vets the SKILL.md frontmatter `name`
# before it can reach a shell.
SKILL_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9._-]*$", re.IGNORECASE)

# Skill folders starting with this are scaffolding, never real skills
# (`_template`, `_recap`).
SKILLS_SKIP_PREFIX = "_"

# VCS and cache folders a skill root can hold beside its skills.
SKILL_SKIP_DIRS = frozenset(
    {".git", ".venv", "venv", "__pycache__", "node_modules", ".idea", ".vscode"}
)

# The optional frontmatter ``icon:`` is a glyph name from the launcher's icon
# sprite, shown in the skill row's avatar. Only the shape is checked here; the
# page draws it only when its sprite has that glyph and falls back to a
# monogram otherwise.
SKILL_ICON_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")


@dataclass(frozen=True)
class Skill:
    """One skill a launcher can list, launch and browse.

    ``id`` is the on-disk folder name, the stable key threaded through the API
    path. ``command`` is the slash-command base used at launch
    (``/journal-daily``): the frontmatter ``name`` when that is a valid slug,
    else the folder name, always validated against :data:`SKILL_SLUG_RE`.
    ``name`` is the display label, ``description`` the one-paragraph blurb and
    ``icon`` the frontmatter's glyph name, or ``""`` when absent or not one.
    """

    id: str
    name: str
    command: str
    description: str
    skill_dir: Path
    icon: str = ""


def read_frontmatter(skill_md: Path) -> dict:
    """Parse the leading ``---`` YAML frontmatter block of a SKILL.md.

    Returns ``{}`` for a missing file, no frontmatter, or unparseable YAML: the
    skill still lists, just with folder-name fallbacks.
    """
    try:
        text = skill_md.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return {}
    if not text.lstrip().startswith("---"):
        return {}
    parts = text.lstrip().split("---", 2)
    if len(parts) < 3:
        return {}
    try:
        data = yaml.safe_load(parts[1]) or {}
    except yaml.YAMLError as exc:
        logger.debug(f"SKILL.md frontmatter parse failed for {skill_md}: {exc}")
        return {}
    return data if isinstance(data, dict) else {}


def first_paragraph(path: Path) -> str:
    """First non-empty, non-heading line of a markdown file, or ``""``."""
    try:
        text = path.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return ""
    for line in text.splitlines():
        stripped = line.strip()
        if stripped and not stripped.startswith("#"):
            return stripped
    return ""


def scan_skills(checkout: Path, subdirs: SkillSubdirs = (CLAUDE_SKILLS,)) -> List[Skill]:
    """List a checkout's skills, merged over its skill roots, by display name.

    A skill whose folder or slash-command a higher-precedence root already took
    is shadowed, as Copilot itself resolves a duplicate name. A skill folder
    that is a link is never read: its real home is a skill pack.
    """
    roots = skill_roots(checkout, subdirs)
    if not roots:
        wanted = ", ".join("/".join(sub) for sub in subdirs)
        logger.warning(f"⚠️ no skills dir under {checkout} ({wanted})")
        return []

    results: List[Skill] = []
    folders: Set[str] = set()
    commands: Set[str] = set()
    for root in roots:
        found = [
            s for s in _scan_root(root)
            if s.id.casefold() not in folders and s.command.casefold() not in commands
        ]
        folders.update(s.id.casefold() for s in found)
        commands.update(s.command.casefold() for s in found)
        results.extend(found)
    # Folder id breaks a display-name tie so the order never rests on the listing.
    results.sort(key=lambda s: (s.name.lower(), s.id))
    return results


def _scan_root(skills_root: Path) -> List[Skill]:
    """The skills directly under one skills root, in folder-name order."""
    results: List[Skill] = []
    # iterdir() order is the filesystem's (sorted on NTFS, arbitrary on APFS).
    for child in sorted(skills_root.iterdir(), key=lambda p: p.name):
        try:
            if not child.is_dir():
                continue
            if is_link(child):
                log_once(("skill-link", str(child)), logging.INFO,
                         f"ℹ️ skill {child.name!r} is a link, not read: list its skill pack instead")
                continue
        except OSError:  # broken junction / permission error
            continue
        folder = child.name
        if folder.startswith(SKILLS_SKIP_PREFIX) or folder in SKILL_SKIP_DIRS:
            continue

        fm = read_frontmatter(child / "SKILL.md")
        fm_name = str(fm.get("name") or "").strip()
        # The slash-command: prefer a valid frontmatter name, else the folder
        # name. If neither is a safe slug, skip the skill.
        command = fm_name if SKILL_SLUG_RE.match(fm_name) else ""
        if not command and SKILL_SLUG_RE.match(folder):
            command = folder
        if not command:
            logger.warning(f"⚠️ skipping skill with unsafe name: {folder!r}")
            continue

        description = str(fm.get("description") or "").strip()
        if not description:
            description = first_paragraph(child / "description.md")
        icon = str(fm.get("icon") or "").strip().lower()
        results.append(
            Skill(
                id=folder,
                name=fm_name or folder,
                command=command,
                description=description,
                skill_dir=child,
                icon=icon if SKILL_ICON_RE.match(icon) else "",
            )
        )
    return results

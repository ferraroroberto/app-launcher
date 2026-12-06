"""The file browser's listing and the conversation-log rename rules, shared by every skill-repo tab.

The listing is kept while no folder in it changed (:class:`DirListingCache`), so
an unchanged tree costs one ``stat`` per folder instead of a walk. Every path a
row carries is a page path (:meth:`SkillRepo.rel`), the only shape a file route
accepts back.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Dict, List, Optional

from src.skill_repo.roots import SkillRepo
from src.skill_repo.stat_cache import DirListingCache

# Files surfaced by the content browser — text-ish only; everything else
# (images, binaries) is skipped. No suffix is treated as text too (some
# notes files carry none).
TEXT_SUFFIXES = frozenset(
    {"", ".md", ".markdown", ".txt", ".json", ".yaml", ".yml", ".csv", ".log"}
)
# Directory names never walked for the browser (VCS / caches).
BROWSE_SKIP_DIRS = frozenset({".git", "__pycache__", ".venv", "node_modules"})

DATE_PREFIX_RE = re.compile(r"^(\d{4}-\d{2}-\d{2}-\d{4}-)")

_walk_cache = DirListingCache()


def sanitize_slug(raw: str) -> str:
    """Lower-case, collapse non-alphanumeric runs to single dashes, trim.

    Server-side mirror of the client slugify — the real guard: even a
    crafted ``slug`` can only ever become ``[a-z0-9-]`` chars, so it can't
    carry a path separator or ``..`` into the new filename.
    """
    return re.sub(r"[^a-z0-9]+", "-", str(raw).strip().lower()).strip("-")


def renamed(old_name: str, slug: str) -> str:
    """New filename: keep the date prefix + extension, swap in ``slug``."""
    stem = Path(old_name).stem
    ext = Path(old_name).suffix
    match = DATE_PREFIX_RE.match(stem)
    prefix = match.group(1) if match else ""
    return f"{prefix}{slug}{ext}"


def rel_to_root(repo: SkillRepo, path: Path) -> str:
    """The page path of ``path`` (the shape the file endpoints use), else its name."""
    return repo.rel(path) or path.name


def walk_files(
    root: Path, repo: SkillRepo, category: Optional[str]
) -> List[Dict[str, str]]:
    """The tree listing of :func:`_walk_files`, kept while no folder in it changed.

    A listing only changes when an entry is added, removed or renamed, which
    moves its folder's mtime. Each call gets its own copy of the rows.
    """
    rows = _walk_cache.get(
        root,
        (str(repo.engine), repo.packs, category),
        lambda: _walk_files(root, repo, category),
        recursive=True,
        skip=BROWSE_SKIP_DIRS,
    )
    return [dict(row) for row in rows]


def _walk_files(
    root: Path, repo: SkillRepo, category: Optional[str]
) -> List[Dict[str, str]]:
    """List text files under ``root`` as ``{path, name, category}`` dicts.

    ``path`` is the page path (:meth:`SkillRepo.rel`, what the file endpoint
    accepts); ``name`` is a readable row label; ``category`` is the caller's
    label, or — when ``None`` — the first path component under ``root`` (so a
    skill's ``memory/observations.md`` lands under category ``memory`` and a
    top-level ``SKILL.md`` under ``skill``). When the category is derived from
    that leading directory, ``name`` drops it — the section header already shows
    it. Sorted by category then path, except ``conversations`` — date-prefixed
    filenames, shown newest-first.
    """
    if not root.is_dir():
        return []
    out: List[Dict[str, str]] = []
    for path in sorted(root.rglob("*")):
        if not path.is_file():
            continue
        if any(part in BROWSE_SKIP_DIRS for part in path.parts):
            continue
        if path.suffix.lower() not in TEXT_SUFFIXES:
            continue
        rel_root = repo.rel(path)
        # An identity row reached through a link resolves elsewhere: not listed.
        if not rel_root or (category == "identity" and path.resolve() != path):
            continue
        rel_name = path.relative_to(root)
        if category is not None:
            cat = category
            name = str(rel_name)
        else:
            parts = rel_name.parts
            if len(parts) > 1:
                cat = parts[0]
                name = str(Path(*parts[1:]))
            else:
                cat = "skill"
                name = str(rel_name)
        out.append({"path": str(rel_root), "name": name, "category": cat})
    out.sort(key=lambda f: (f["category"], f["path"]))
    # The sort above groups conversations into one contiguous run (category
    # is the primary key) — reverse just that run so the newest log shows
    # first, leaving every other category's A-Z order untouched.
    convos = [f for f in out if f["category"] == "conversations"]
    if convos:
        start = out.index(convos[0])
        out[start:start + len(convos)] = reversed(convos)
    return out

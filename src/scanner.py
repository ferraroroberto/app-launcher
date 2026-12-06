"""Filesystem scanner for the unified app registry.

Two pieces of discovery share this module:

- ``scan_project_dirs(projects_dir, ignore)`` — lists the **direct child
  directories** of ``projects_dir``, dropping VCS / build noise and any
  directory whose name matches a gitignore-style ignore pattern. Each
  surviving directory becomes a ``claude-code`` row. There is no scan
  step and no on-disk marker file — the directory listing is the source
  of truth, recomputed live on every request.

- ``scan_app_bats(scan_root)`` — walks ``scan_root`` recursively
  looking at every ``*.bat``, classifies via ``classify_bat``, and
  returns ``(path, kind)`` pairs for kinds ``streamlit``, ``webapp``,
  ``tunnel``, ``tray``.

The two scans run independently — a Claude Code project never collides
with an Apps row because Claude Code rows have no ``bat_path`` (the
launcher launches ``claude`` in the directory directly).
"""

from __future__ import annotations

import configparser
import fnmatch
import logging
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import yaml

from src._tunnel_config import read_tunnel_hostname
from src.git_upstream.ref_memo import memoized
from src.git_utils import resolve_default_ref, run_git
from src.skill_repo.links import is_link

logger = logging.getLogger(__name__)

APPS_SCAN_SKIP_DIRS = frozenset(
    {".venv", "venv", "__pycache__", "node_modules", "certificates", ".git", "old"}
)

# Directories never offered as Claude Code projects, regardless of the
# user's ignore list — VCS metadata, virtualenvs, build caches, IDE dirs.
PROJECT_SCAN_SKIP_DIRS = frozenset(
    {".git", ".venv", "venv", "__pycache__", "node_modules", ".idea", ".vscode"}
)

# kind constants — used as string literals everywhere else.
KIND_CLAUDE_CODE = "claude-code"
KIND_STREAMLIT = "streamlit"
KIND_WEBAPP = "webapp"
KIND_TUNNEL = "tunnel"
KIND_TRAY = "tray"
KIND_MINI = "mini"

# ``claude-code`` rows are computed live (see registry.py's module
# docstring) and never persisted in apps.json, so it is deliberately
# excluded here — a stray/hand-edited row with that kind must be
# rejected by :func:`src.registry.load_registry`, not silently kept.
VALID_KINDS = frozenset(
    {KIND_STREAMLIT, KIND_WEBAPP, KIND_TUNNEL, KIND_TRAY, KIND_MINI}
)


@dataclass(frozen=True)
class ProjectDir:
    """A project directory the Coding tab can launch a coding agent in.

    ``project_dir`` is the directory the agent will be cwd'd into; ``id``
    is a stable slug of its name; ``name`` is the **bare on-disk folder
    name**, shown verbatim on the tile (no prettification — that's the
    Coding-tab tile design).
    """

    id: str
    name: str
    project_dir: Path


# ----------------------------------------------------------- pretty names


def pretty_folder_name(folder: Path) -> str:
    """A folder's name as a row label: sentence case, the one casing every
    label of the app shares (``mass-html-to-markdown`` -> ``Mass html to markdown``)."""
    parts = [p for p in re.split(r"[_\-\s]+", folder.name) if p]
    if not parts:
        parts = [folder.name]
    return " ".join([parts[0].capitalize()] + [p.lower() for p in parts[1:]])


def slugify(value: str) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9]+", "-", value).strip("-").lower()
    return cleaned or "app"


# ----------------------------------------------------------- claude code


def dir_ignored(name: str, patterns: Sequence[str]) -> bool:
    """Return ``True`` when directory ``name`` matches any ignore pattern.

    Patterns are gitignore-style and matched case-insensitively against
    the bare directory name: a plain entry matches by name, ``*`` / ``?``
    globs are honoured (e.g. ``*-old`` or ``tmp?``). Since the scan only
    ever looks one level deep, slashes carry no extra meaning.
    """
    lowered = name.lower()
    for pattern in patterns:
        pat = str(pattern).strip().lower()
        if pat and fnmatch.fnmatch(lowered, pat):
            return True
    return False


def scan_project_dirs(
    projects_dir: Path, ignore: Optional[Sequence[str]] = None
) -> List[ProjectDir]:
    """List direct child directories of ``projects_dir`` as launchable rows.

    Always-skips :data:`PROJECT_SCAN_SKIP_DIRS`; additionally drops any
    directory whose name matches an entry in ``ignore`` (see
    :func:`dir_ignored`). Results are sorted by name, case-insensitively.
    """
    if not projects_dir.is_dir():
        logger.warning(f"⚠️ Projects dir does not exist: {projects_dir}")
        return []

    patterns = list(ignore or [])
    results: List[ProjectDir] = []
    for child in projects_dir.iterdir():
        try:
            if not child.is_dir():
                continue
        except OSError:  # broken junction / permission error
            continue
        if child.name in PROJECT_SCAN_SKIP_DIRS:
            continue
        if dir_ignored(child.name, patterns):
            continue
        results.append(
            ProjectDir(
                id=slugify(child.name),
                name=child.name,
                project_dir=child,
            )
        )
    results.sort(key=lambda p: p.name.lower())
    return results


# ------------------------------------------------------------- life-os skills

# A skill's slash-command / folder name must be a safe slug — it is
# interpolated into the launch command line (`claude … /<name>`), so any
# value that isn't a bare kebab token is rejected outright rather than
# quoted. Directory names are inherently filesystem-safe; this also vets
# the SKILL.md frontmatter `name` before it can reach a shell.
_SKILL_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9._-]*$", re.IGNORECASE)

# Skill folders whose name starts with these are scaffolding, never real
# skills (`_template`, `_recap`); plus the usual VCS / cache noise.
_SKILLS_SKIP_PREFIX = "_"

# The optional frontmatter ``icon:``: a glyph name from the launcher's
# icon sprite, shown in the skill row's avatar. Only the shape is checked
# here; the page draws it only when its sprite has that glyph, and falls back
# to a monogram otherwise. The launcher ships no per-skill glyphs: the owner
# picks them in their own skill files.
_SKILL_ICON_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")


@dataclass(frozen=True)
class Skill:
    """One life-os skill the Life OS tab can launch and browse.

    ``id`` is the on-disk folder name — the stable key threaded through
    the API path (``/api/life-os/skills/<id>/…``). ``command`` is the
    slash-command base used at launch (``/journal-daily``); it is the
    frontmatter ``name`` when that is a valid slug, else the folder name,
    and is always validated against :data:`_SKILL_SLUG_RE`. ``name`` is
    the display label; ``description`` the one-paragraph blurb; ``icon`` the
    frontmatter's glyph name, or ``""`` when absent or not a glyph name.
    """

    id: str
    name: str
    command: str
    description: str
    skill_dir: Path
    icon: str = ""


def _read_frontmatter(skill_md: Path) -> dict:
    """Parse the leading ``---`` YAML frontmatter block of a SKILL.md.

    Returns ``{}`` for a missing file, no frontmatter, or unparseable
    YAML — the skill still lists, just with folder-name fallbacks.
    """
    try:
        text = skill_md.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return {}
    if not text.lstrip().startswith("---"):
        return {}
    # Strip a leading blank line / BOM, then split on the fence markers.
    body = text.lstrip()
    parts = body.split("---", 2)
    if len(parts) < 3:
        return {}
    try:
        data = yaml.safe_load(parts[1]) or {}
    except yaml.YAMLError as exc:
        logger.debug(f"SKILL.md frontmatter parse failed for {skill_md}: {exc}")
        return {}
    return data if isinstance(data, dict) else {}


def _first_paragraph(path: Path) -> str:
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


# Linked skill folders already logged, so a skills poll logs each one once.
_LINKED_SKILLS_LOGGED: set = set()


def skills_dir_for(life_os_dir: Path) -> Path:
    """The skills root inside a life-os checkout (``.claude/skills``)."""
    return life_os_dir / ".claude" / "skills"


def scan_skills(life_os_dir: Path) -> List[Skill]:
    """List the life-os skills under ``<life_os_dir>/.claude/skills``.

    Modelled on :func:`scan_project_dirs`: every direct child directory
    whose name does **not** start with ``_`` (scaffolding) and isn't VCS
    noise becomes a :class:`Skill`. ``SKILL.md`` frontmatter supplies the
    slash-command ``name`` and the ``description``; both fall back
    gracefully (folder name, then ``description.md`` first paragraph).
    Results are sorted alphabetically by display name. A skill whose
    folder name and frontmatter name are both invalid slugs is dropped —
    it could not be launched safely anyway.
    """
    skills_root = skills_dir_for(life_os_dir)
    if not skills_root.is_dir():
        logger.warning(f"⚠️ life-os skills dir does not exist: {skills_root}")
        return []

    results: List[Skill] = []
    for child in skills_root.iterdir():
        try:
            if not child.is_dir():
                continue
            # A linked skill is read from its own home (a skill pack in
            # `life_os_packs`), never through the link.
            if is_link(child):
                if str(child) not in _LINKED_SKILLS_LOGGED:
                    _LINKED_SKILLS_LOGGED.add(str(child))
                    logger.info(f"ℹ️ Life OS skill {child.name!r} is a link, not read: "
                                "list its skill pack in life_os_packs")
                continue
        except OSError:  # broken junction / permission error
            continue
        folder = child.name
        if folder.startswith(_SKILLS_SKIP_PREFIX):
            continue
        if folder in PROJECT_SCAN_SKIP_DIRS:
            continue

        fm = _read_frontmatter(child / "SKILL.md")
        fm_name = str(fm.get("name") or "").strip()
        # The slash-command: prefer a valid frontmatter name, else the
        # folder name. If neither is a safe slug, skip the skill.
        command = fm_name if _SKILL_SLUG_RE.match(fm_name) else ""
        if not command and _SKILL_SLUG_RE.match(folder):
            command = folder
        if not command:
            logger.warning(
                f"⚠️ skipping life-os skill with unsafe name: {folder!r}"
            )
            continue

        description = str(fm.get("description") or "").strip()
        if not description:
            description = _first_paragraph(child / "description.md")
        icon = str(fm.get("icon") or "").strip().lower()

        results.append(
            Skill(
                id=folder,
                name=fm_name or folder,
                command=command,
                description=description,
                skill_dir=child,
                icon=icon if _SKILL_ICON_RE.match(icon) else "",
            )
        )
    results.sort(key=lambda s: s.name.lower())
    return results


# ----------------------------------------------------------- github repo


def _normalise_github_url(url: str) -> Optional[str]:
    """Turn a git remote URL into a browsable GitHub repo URL, or ``None``.

    Handles the three common remote forms — SCP-style SSH
    (``git@github.com:owner/repo.git``), HTTPS
    (``https://github.com/owner/repo.git``), and the explicit
    ``ssh://git@github.com/owner/repo`` form. Any non-GitHub host yields
    ``None``. A trailing ``.git`` and surrounding slashes are stripped.
    """
    scp = re.match(r"git@github\.com:(.+)", url, re.IGNORECASE)
    if scp:
        path = scp.group(1)
    else:
        proto = re.match(
            r"(?:https?|ssh|git)://(?:[^@/]+@)?github\.com/(.+)",
            url,
            re.IGNORECASE,
        )
        if not proto:
            return None
        path = proto.group(1)

    path = path.strip("/")
    if path.lower().endswith(".git"):
        path = path[:-4]
    path = path.strip("/")
    return f"https://github.com/{path}" if path else None


def github_repo_url(project_dir: Path) -> Optional[str]:
    """Resolve the GitHub repo URL for a project from its ``origin`` remote.

    Reads ``<project_dir>/.git/config`` directly — no ``git`` subprocess
    — and normalises the ``origin`` remote URL via
    :func:`_normalise_github_url`. Returns ``None`` when the folder has
    no ``.git/config``, no ``origin`` remote, or a non-GitHub remote.
    """
    config_path = project_dir / ".git" / "config"
    if not config_path.is_file():
        return None

    # strict=False: git's config format allows a key to repeat within a
    # section (multivar), and tools like VS Code do write duplicates
    # (e.g. vscode-merge-base) — configparser's default strict mode
    # rejects those. We only read remote.origin.url, where last wins.
    parser = configparser.ConfigParser(strict=False)
    try:
        parser.read(config_path, encoding="utf-8")
    except (OSError, configparser.Error) as exc:
        logger.warning(f"⚠️  Could not read {config_path} ({exc})")
        return None

    raw = parser.get('remote "origin"', "url", fallback=None)
    if not raw:
        return None
    return _normalise_github_url(raw.strip())


# ------------------------------------------------------------- git status


@dataclass(frozen=True)
class GitStatus:
    """The git state of one project, for the Coding tab's on-demand flags.

    ``is_git`` is ``False`` for a folder with no usable git repo (or when
    ``git`` isn't on PATH). ``branch`` is the current branch name, or
    ``None`` when detached / unborn. ``default_branch`` is the repo's
    resolved default (``origin/HEAD`` → ``main`` → ``master``), or
    ``None`` when it can't be determined. ``dirty`` is ``True`` when the
    working tree has any uncommitted or untracked changes.
    """

    is_git: bool
    branch: Optional[str]
    default_branch: Optional[str]
    dirty: bool

    @property
    def on_default_branch(self) -> bool:
        """``True`` on the default branch — and whenever the branch or the
        default can't be pinned down, so the "off main" (yellow) cue only
        fires on a *known* non-default branch, never on an ambiguous one."""
        if self.branch is None or self.default_branch is None:
            return True
        return self.branch == self.default_branch

    def to_dict(self) -> Dict[str, Any]:
        return {
            "is_git": self.is_git,
            "branch": self.branch,
            "default_branch": self.default_branch,
            "on_default_branch": self.on_default_branch,
            "dirty": self.dirty,
        }


_NOT_GIT = GitStatus(is_git=False, branch=None, default_branch=None, dirty=False)


def _run_git(project_dir: Path, args: Sequence[str]) -> Optional[str]:
    """Run ``git -C <project_dir> <args>`` and return stripped stdout.

    Returns ``None`` on any non-zero exit, missing ``git`` binary, or
    timeout — callers treat ``None`` as "couldn't determine". Thin wrapper
    around the shared :func:`src.git_utils.run_git` with this
    module's own 10s timeout (``git status`` can run longer than a plain
    rev-parse).
    """
    return run_git(project_dir, args, timeout=10)


def _default_branch(project_dir: Path) -> Optional[str]:
    """Resolve the repo's default branch: ``origin/HEAD`` → ``main`` → ``master``.

    Prefers the symbolic ``origin/HEAD`` ref (set on clone); falls back to
    whichever of ``main`` / ``master`` exists as a local branch. ``None``
    when none of these resolve. Thin wrapper around the shared
    :func:`src.git_utils.resolve_default_ref` that adapts the
    local ``refs/heads/*`` fallback shape to this module's bare-name return.
    """
    ref = memoized(
        project_dir,
        "default_ref",
        lambda: resolve_default_ref(
            project_dir,
            fallback_refs=("refs/heads/main", "refs/heads/master"),
            timeout=10,
        ),
    )
    if ref is None:
        return None
    # "origin/main" -> "main"; "refs/heads/main" -> "main"
    return ref.rsplit("/", 1)[-1]


def git_status(project_dir: Path) -> GitStatus:
    """Branch + clean/dirty for one project directory.

    Unlike :func:`github_repo_url` (a plain ``.git/config`` read), this
    shells out to ``git`` — ``status --porcelain=v2 --branch`` for the
    current branch and dirty flag in one call, then a default-branch
    resolve. Fanned out across threads by ``/api/claude-code/git-status``
    on a slow (~45 s) poll — the per-file detail is deliberately
    dropped here so that poll stays cheap; :mod:`src.session_view.git_changes` lists
    it on demand. Non-git folders and any git failure return
    :data:`_NOT_GIT`.
    """
    if not (project_dir / ".git").exists():
        return _NOT_GIT

    out = _run_git(project_dir, ["status", "--porcelain=v2", "--branch"])
    if out is None:
        return _NOT_GIT

    branch: Optional[str] = None
    dirty = False
    for line in out.splitlines():
        if line.startswith("# branch.head "):
            head = line[len("# branch.head ") :].strip()
            branch = None if head == "(detached)" else head
        elif line and not line.startswith("#"):
            # Any non-header line is a changed / untracked entry.
            dirty = True

    return GitStatus(
        is_git=True,
        branch=branch,
        default_branch=_default_branch(project_dir),
        dirty=dirty,
    )


# ----------------------------------------------------------- apps (bats)


def classify_bat(bat_path: Path) -> Optional[str]:
    """Return ``"tray"`` | ``"streamlit"`` | ``"webapp"`` | ``"tunnel"`` | ``None``.

    Classification is mutually exclusive — the first match wins:

    * ``tray`` — filename stem is ``tray`` AND the body references
      ``tray_lifecycle.ps1``, the one shared marker every
      fleet ``tray.bat`` carries (project-scaffolding's tray.bat.template).
      Checked first: a tray.bat never also matches the other signatures.
    * ``streamlit`` — body contains ``streamlit run``. Bats that *also*
      embed ``cloudflared tunnel`` inline (e.g. hybrid ``launch_server.bat``)
      stay in this bucket; they don't write a URL file we can surface.
    * ``tunnel`` — filename stem contains ``tunnel`` AND body references
      ``uvicorn`` / ``run_tunnel`` / ``cloudflared``. These are the
      only bats we surface a tunnel URL for.
    * ``webapp`` — body runs ``uvicorn`` (or imports ``app.webapp.server``).

    A bat matching none of these is read one level further: the ``.py`` files
    it runs inside its own folder get the streamlit / tunnel / webapp checks too.
    """
    try:
        text = bat_path.read_text(encoding="utf-8", errors="ignore").lower()
    except OSError:
        return None
    stem = bat_path.stem.lower()
    if stem == "tray" and "tray_lifecycle.ps1" in text:
        return KIND_TRAY
    kind = _classify_launch_text(stem, text, is_script=False)
    if kind is not None:
        return kind
    # The bat's own text matched nothing: it may hand off to a ``.py`` wrapper
    # that starts the server. One level only, read-only, inside the bat's folder.
    for script in _wrapper_scripts(bat_path, text):
        script_text = _read_script_text(script)
        if script_text is None:
            continue
        kind = _classify_launch_text(stem, script_text, is_script=True)
        if kind is not None:
            return kind
    return None


# A script starts Streamlit in code, not only through the ``streamlit run`` CLI.
_SCRIPT_STREAMLIT_RE = re.compile(
    r"""streamlit["'\s,]+run\b|streamlit\.web\b[^\n]*\b(?:cli|bootstrap)\b""",
)
# Matches a ``.py`` path a bat runs; ``%~dp0`` / ``%CD%`` prefixes are stripped after.
_BAT_PY_PATH_RE = re.compile(r"""[^\s"'<>|&^=,;()]+\.py\b""", re.IGNORECASE)
_BAT_DIR_PREFIX_RE = re.compile(r"^(?:%~dp0|%cd%)[\\/]*", re.IGNORECASE)
_MAX_WRAPPER_SCRIPTS = 8
# A launcher script is a few lines; a cap keeps a scan from reading a huge file.
_MAX_SCRIPT_BYTES = 256 * 1024


def _classify_launch_text(stem: str, text: str, *, is_script: bool) -> Optional[str]:
    """The streamlit / tunnel / webapp signatures over lower-cased ``text``.

    ``is_script`` widens the streamlit signature to the in-code ways a wrapper
    starts it; ``uvicorn`` already covers a direct ``uvicorn.run(``.
    """
    if "streamlit run" in text or (is_script and _SCRIPT_STREAMLIT_RE.search(text)):
        return KIND_STREAMLIT
    has_tunnel_signal = any(
        token in text for token in ("uvicorn", "run_tunnel", "cloudflared")
    )
    if "tunnel" in stem and has_tunnel_signal:
        return KIND_TUNNEL
    if (
        "uvicorn" in text
        or "app.webapp.server" in text
        or "app/webapp/server" in text
    ):
        return KIND_WEBAPP
    return None


def _wrapper_scripts(bat_path: Path, text: str) -> List[Path]:
    """Existing ``.py`` files ``text`` runs, kept to the bat's own folder.

    A path that is absolute, climbs out with ``..`` or goes through a symlink
    leaving the folder is dropped, so the scan never wanders outside the repo.
    """
    try:
        root = bat_path.parent.resolve()
    except OSError:
        return []
    scripts: List[Path] = []
    for match in _BAT_PY_PATH_RE.findall(text):
        # A bat writes backslashes; POSIX reads them as part of a file name.
        rel = _BAT_DIR_PREFIX_RE.sub("", match).replace("\\", "/")
        if not rel or "%" in rel:
            continue
        try:
            candidate = (root / rel).resolve()
            inside = candidate.is_relative_to(root) and candidate.is_file()
        except (OSError, ValueError):
            continue
        if inside and candidate not in scripts:
            scripts.append(candidate)
        if len(scripts) >= _MAX_WRAPPER_SCRIPTS:
            break
    return scripts


def _read_script_text(script: Path) -> Optional[str]:
    """Lower-cased head of ``script``, or ``None`` when it cannot be read."""
    try:
        with script.open("rb") as handle:
            raw = handle.read(_MAX_SCRIPT_BYTES)
    except OSError:
        return None
    return raw.decode("utf-8", errors="ignore").lower()


def scan_app_bats(scan_root: Path) -> List[Tuple[Path, str]]:
    """Recursively scan ``scan_root``, returning ``(path, kind)`` pairs.

    Skips ``APPS_SCAN_SKIP_DIRS`` and unclassifiable bats. The skip is
    applied by pruning ``dirnames`` during the walk — ``.venv`` /
    ``node_modules`` / ``__pycache__`` are never descended into, which is
    the whole reason this scan is fast on a tree of sibling repos.
    """
    if not scan_root.is_dir():
        logger.warning(f"⚠️ Apps scan root does not exist: {scan_root}")
        return []

    found: List[Tuple[Path, str]] = []
    for dirpath, dirnames, filenames in os.walk(scan_root, topdown=True):
        dirnames[:] = [d for d in dirnames if d not in APPS_SCAN_SKIP_DIRS]
        for filename in filenames:
            if not filename.lower().endswith(".bat"):
                continue
            bat = Path(dirpath) / filename
            kind = classify_bat(bat)
            if kind is not None:
                found.append((bat, kind))
            else:
                logger.info(
                    f"ℹ️ Apps scan: unclassified bat {bat.relative_to(scan_root)}"
                )
    found.sort(key=lambda pair: pair[0])
    return found


def scan_mini_bats(mini_root: Path) -> List[Path]:
    """The ``*.bat`` files directly inside ``mini_root``, sorted by name.

    Not recursive and not classified: a mini app is any bat the owner keeps in
    that one folder, whatever it runs, so the body checks ``scan_app_bats``
    applies to a tree of repos have no meaning here.
    """
    if not mini_root.is_dir():
        logger.warning(f"⚠️ Mini apps folder does not exist: {mini_root}")
        return []
    found: List[Path] = []
    try:
        children = list(mini_root.iterdir())
    except OSError as exc:
        logger.warning(f"⚠️ Could not list the mini apps folder {mini_root}: {exc}")
        return []
    for child in children:
        try:
            if child.suffix.lower() == ".bat" and child.is_file():
                found.append(child)
        except OSError:  # broken link / permission error
            continue
    found.sort(key=lambda p: p.name.lower())
    return found


def app_id_from_path(bat_path: Path, scan_root: Path) -> str:
    """Stable id derived from the bat's path relative to ``scan_root``."""
    try:
        rel = bat_path.resolve().relative_to(scan_root)
    except ValueError:
        rel = Path(bat_path.name)
    return slugify(str(rel.with_suffix("")))


def tunnel_url_for(bat_path: Path) -> Optional[str]:
    """Resolve a tunnel app's public URL.

    Prefers ``<bat.parent>/webapp/last_tunnel_url.txt`` — written at
    runtime, and includes the app's ``?token=`` when it has one. Falls
    back to the ingress hostname statically configured in
    ``<bat.parent>/webapp/cloudflared.yml``, so a sibling whose tray
    never writes the URL file (older template versions) still surfaces
    its named-tunnel URL.
    """
    webapp_dir = bat_path.parent / "webapp"
    try:
        text = (webapp_dir / "last_tunnel_url.txt").read_text(
            encoding="utf-8"
        ).strip()
        if text:
            return text
    except (OSError, UnicodeDecodeError):
        pass
    # Same cloudflared-config reader the tray uses — one
    # ``yaml.safe_load`` + ``ingress[].hostname`` walk, not a second copy.
    host = read_tunnel_hostname(webapp_dir / "cloudflared.yml")
    return f"https://{host}" if host else None

"""Settings > Documents: the fleet's sources of truth, read from disk.

The owner lists documents in ``webapp_config.json`` as ``{id, title, repo,
path}`` rows, each with an optional ``section`` that groups it in Settings. A browser never names a path: it asks for an ``id`` from this
list, and this module is the only place an ``id`` becomes a file. Two layers
keep the read inside the fleet:

- **Entry validation** (:func:`parse_documents`): ``repo`` is one bare folder
  name, ``path`` a relative ``.md`` path with no ``..``, drive letter or
  backslash. A row that fails is dropped with a warning; the rest still load.
- **The jail** (:func:`read_document`, :func:`last_changed`): the file is
  resolved under ``<projects_dir>/<repo>`` and refused unless its real path
  stays inside that folder, so a symlink pointing out is refused too.

The documents a button in the UI opens by id (``data-open-document``) are
built in (:data:`BUILTIN_DOCUMENTS`) and merged under the config's list
(:func:`merged_documents`), so a config written before such a button existed
still serves it; a config row with the same id replaces the built-in. The
Settings list stays the config's own rows, so a built-in is opened by its
button only.

A relative Markdown link inside a document is resolved here too
(:func:`linked_documents`), against the list only, so the browser follows it
by ``id`` and still never names a path.

``repo`` is the primary checkout's folder name, so a sibling worktree
(``<repo>-wt-N``) is never read. Logic layer: no UI imports.
"""

from __future__ import annotations

import logging
import posixpath
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional
from urllib.parse import quote, unquote

from src.scanner import github_repo_url

logger = logging.getLogger(__name__)

# A document is prose a phone reads; past this the endpoint says so instead of
# cutting it off mid-table.
MAX_DOCUMENT_BYTES = 512 * 1024

_ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
# One bare folder name: no separator, no leading dot (so no ``.``/``..``/``.git``).
_REPO_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.-]{0,99}$")
# ``<repo>-wt-<N>`` is an isolated worktree of ``<repo>``, never the checkout
# that holds the merged document.
_WORKTREE_RE = re.compile(r"-wt-\d+$")
_MAX_TITLE = 120
# The groups Settings shows, in the order it shows them. A row with no section,
# or one not named here, falls under DEFAULT_SECTION, which is shown last.
SECTIONS = ("Start here", "This app", "Chief", "Fleet")
DEFAULT_SECTION = "Other"
# The target of an inline Markdown link, ``[text](target)``.
_LINK_RE = re.compile(r"\]\(([^()\s]+)\)")


@dataclass(frozen=True)
class Document:
    """One validated allowlist entry."""

    id: str
    title: str
    repo: str
    path: str
    section: str = DEFAULT_SECTION


# One per id a ``data-open-document`` button names: the UI needs these to open
# whatever the machine-local config lists, so they cannot live only there.
BUILTIN_DOCUMENTS = (
    Document(
        "grok-bot-skill-pack", "Grok Bot directive", "fleet-config",
        "docs/grok-bot-skill-pack.md", "Fleet",
    ),
    Document(
        "chief-prompt", "Chief prompt", "fleet-config",
        ".claude/skills/chief/SKILL.md", "Chief",
    ),
)


class DocumentError(Exception):
    """A read that cannot be served; ``kind`` says which condition.

    Distinct kinds so the phone can tell a missing file from an oversize one:
    ``not_found`` / ``outside`` / ``too_large`` / ``unreadable``.
    """

    def __init__(self, kind: str, detail: str) -> None:
        super().__init__(detail)
        self.kind = kind
        self.detail = detail


def _reject(index: int, why: str) -> None:
    logger.warning("⚠️  documents[%d] dropped: %s", index, why)


def _path_problem(path: str) -> Optional[str]:
    if not path or path != path.strip():
        return "path is empty or padded with spaces"
    if "\\" in path:
        return "path must use forward slashes"
    if path.startswith("/") or re.match(r"^[A-Za-z]:", path):
        return "path must be relative (no leading slash or drive letter)"
    if any(part in ("", ".", "..") for part in path.split("/")):
        return "path must not contain '..', '.' or empty segments"
    if not path.lower().endswith(".md"):
        return "path must end in .md"
    return None


def _section_of(index: int, value: Any) -> str:
    """The row's section, or :data:`DEFAULT_SECTION` when absent or not a known one.

    A bad value costs the row its grouping only: it is a label, not a path, so
    the document still lists and opens.
    """
    if value is None:
        return DEFAULT_SECTION
    if isinstance(value, str) and value.strip() in (*SECTIONS, DEFAULT_SECTION):
        return value.strip()
    logger.warning(
        "⚠️  documents[%d] section %r is not one of %s; listed under %s",
        index, value, ", ".join(SECTIONS), DEFAULT_SECTION,
    )
    return DEFAULT_SECTION


def parse_documents(raw: Any) -> List[Document]:
    """The allowlist from the config's ``documents`` value, bad rows dropped."""
    if not isinstance(raw, list):
        return []
    out: List[Document] = []
    seen: set[str] = set()
    for index, row in enumerate(raw):
        if not isinstance(row, dict):
            _reject(index, "not an object")
            continue
        ident, title = row.get("id"), row.get("title")
        repo, path = row.get("repo"), row.get("path")
        if not all(isinstance(v, str) for v in (ident, title, repo, path)):
            _reject(index, "id, title, repo and path must all be text")
            continue
        title = title.strip()
        problem = None
        if not _ID_RE.match(ident):
            problem = "id must be a short lowercase slug"
        elif ident in seen:
            problem = f"id {ident!r} is used twice"
        elif not title or len(title) > _MAX_TITLE:
            problem = "title is empty or too long"
        elif not _REPO_RE.match(repo) or _WORKTREE_RE.search(repo):
            problem = "repo must be one primary-checkout folder name"
        else:
            problem = _path_problem(path)
        if problem:
            _reject(index, problem)
            continue
        seen.add(ident)
        out.append(Document(ident, title, repo, path, _section_of(index, row.get("section"))))
    return out


def merged_documents(raw: Any) -> List[Document]:
    """The config's documents followed by each built-in the config does not list.

    A config row wins over a built-in of the same id, so the owner can repoint
    one; a built-in only fills a gap. Used to read a document and to resolve
    its links, never to list.
    """
    configured = parse_documents(raw)
    listed = {d.id for d in configured}
    return configured + [d for d in BUILTIN_DOCUMENTS if d.id not in listed]


def find_document(documents: Iterable[Document], doc_id: str) -> Optional[Document]:
    return next((d for d in documents if d.id == doc_id), None)


def _resolve(projects_dir: str, doc: Document) -> Path:
    """The document's real path, or a :class:`DocumentError`.

    Both the repo folder and the file are resolved (symlinks and junctions
    followed) and must stay under their parent, so nothing outside the fleet
    root is ever opened.
    """
    try:
        root = Path(projects_dir).resolve()
        repo_dir = (root / doc.repo).resolve()
        target = (repo_dir / doc.path).resolve()
    except (OSError, ValueError) as exc:
        raise DocumentError("unreadable", f"could not resolve the path: {exc}")
    if repo_dir.parent != root:
        raise DocumentError("outside", "the repo folder is outside the fleet root")
    try:
        target.relative_to(repo_dir)
    except ValueError:
        raise DocumentError("outside", "the file resolves outside its repo")
    if not target.is_file():
        raise DocumentError("not_found", "file not found")
    return target


def _iso(timestamp: float) -> str:
    return datetime.fromtimestamp(timestamp, tz=timezone.utc).isoformat(timespec="seconds")


def last_changed(projects_dir: str, doc: Document) -> Optional[str]:
    """The file's modification time (UTC ISO), or ``None`` when it cannot be read.

    A plain ``stat``, no ``git`` spawn: a pull rewrites only files whose
    content changed, so this tracks real changes on this host.
    """
    try:
        return _iso(_resolve(projects_dir, doc).stat().st_mtime)
    except (DocumentError, OSError):
        return None


def _section_rank(doc: Document) -> int:
    order = (*SECTIONS, DEFAULT_SECTION)
    return order.index(doc.section)


def list_documents(projects_dir: str, documents: Iterable[Document]) -> List[Dict[str, Any]]:
    """One row per document for the Settings list, grouped in section order.

    The order is the one place the sections are ranked, so the page just groups
    by first appearance; within a section the configured order is kept.
    ``updated`` is ``None`` when the file cannot be read.
    """
    return [
        {
            "id": d.id,
            "title": d.title,
            "repo": d.repo,
            "section": d.section,
            "updated": last_changed(projects_dir, d),
        }
        for d in sorted(documents, key=_section_rank)
    ]


def github_file_url(projects_dir: str, doc: Document) -> Optional[str]:
    """The document's page on github.com, or ``None`` without a GitHub remote.

    Built from the repo's ``origin`` remote and the configured ``path`` only,
    so no local path leaves the host. ``HEAD`` is the ref because github.com
    redirects it to the repo's default branch, which spares a ``git`` spawn
    per read.
    """
    base = github_repo_url(Path(projects_dir).resolve() / doc.repo)
    if base is None:
        return None
    return f"{base}/blob/HEAD/{quote(doc.path, safe='/')}"


def linked_documents(doc: Document, content: str, listed: Iterable[Document]) -> Dict[str, str]:
    """``{href as written: id}`` for ``content``'s relative links to listed documents.

    A text match against the list, with no filesystem read: a link to anything
    else, another repo, an absolute path or a URL is left out.
    """
    ids = {(d.repo, d.path): d.id for d in listed}
    folder = posixpath.dirname(doc.path)
    links: Dict[str, str] = {}
    for href in _LINK_RE.findall(content):
        target = unquote(href.split("#", 1)[0])
        # A colon is a URL scheme or a drive letter, never a relative path.
        if not target or target.startswith("/") or ":" in target:
            continue
        ident = ids.get((doc.repo, posixpath.normpath(posixpath.join(folder, target))))
        if ident and ident != doc.id:
            links[href] = ident
    return links


def read_document(projects_dir: str, doc: Document, listed: Iterable[Document] = ()) -> Dict[str, Any]:
    """The document's text and metadata, or a :class:`DocumentError`."""
    target = _resolve(projects_dir, doc)
    try:
        with target.open("rb") as handle:
            raw = handle.read(MAX_DOCUMENT_BYTES + 1)
        updated = _iso(target.stat().st_mtime)
    except OSError as exc:
        raise DocumentError("unreadable", f"could not read the file: {exc}")
    if len(raw) > MAX_DOCUMENT_BYTES:
        raise DocumentError(
            "too_large",
            f"document is over the {MAX_DOCUMENT_BYTES // 1024} KB limit",
        )
    content = raw.decode("utf-8", errors="replace")
    return {
        "id": doc.id,
        "title": doc.title,
        "repo": doc.repo,
        "updated": updated,
        "content": content,
        "bytes": len(raw),
        "github_url": github_file_url(projects_dir, doc),
        "links": linked_documents(doc, content, listed),
    }

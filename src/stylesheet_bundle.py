"""The page's stylesheets as one response.

``index.html`` links dozens of stylesheets in cascade order. Over HTTP/1.1 a browser
holds six connections per origin, so each extra request queues behind the
others on a phone. The source files stay separate for editing; at server
start they are concatenated, in the order ``index.html`` links them, into one
body served at ``/static/bundle.css`` and the served page links only that.

Source comments are left out of that body: they are most of its gzipped size,
and the page's first load has a per-response byte budget
(``tests/unit/shell/test_first_load_budget.py``). ``/*! ... */`` banners
(licences) stay, as in the served JavaScript (``app/webapp/static_trim.py``).

Concatenation keeps the cascade because it is the link order. The sheets use
no ``@import``/``@charset`` (which only work at the top of a sheet) and no
relative ``url()`` (which would resolve against the bundle's path), and
``tests/unit/static_ui/test_stylesheet_bundle.py`` pins both.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import List, Optional

BUNDLE_RELPATH = "bundle.css"

# Only the exact form index.html writes; any other <link> shape is left alone.
_LINK_RE = re.compile(
    r"""[ \t]*<link rel="stylesheet" href="/static/([\w\-./]+\.css)(?:\?v=[^"]*)?">[ \t]*\n?"""
)

# Strings, unquoted url() bodies and escapes are matched ahead of comments, so a
# "/*" inside one is never read as the start of a comment.
_TOKEN_RE = re.compile(
    r"""(?P<keep>"(?:\\.|[^"\\\n])*"|'(?:\\.|[^'\\\n])*'|url\(\s*[^\s'")](?:\\.|[^)\\])*\)|\\.)"""
    r"""|(?P<comment>/\*.*?(?:\*/|\Z))""",
    re.S | re.I,
)


def strip_comments(css: str) -> str:
    """``css`` without its comments, ``/*!`` banners excepted."""

    def _sub(match: re.Match) -> str:
        comment = match.group("comment")
        if comment is None or comment.startswith("/*!"):
            return match.group(0)
        before = css[max(match.start() - 1, 0) : match.start()]
        after = css[match.end() : match.end() + 1]
        # Between two non-space characters a comment is what keeps them separate
        # tokens (``1px/* */2px``), and a space would turn ``.a/* */.b`` into a
        # descendant selector, so an empty comment stays there.
        return "/**/" if before.strip() and after.strip() else ""

    return _TOKEN_RE.sub(_sub, css)


def linked_stylesheets(shell: str) -> List[str]:
    """Static-relative paths of the stylesheet links in ``shell``, in link order."""
    return _LINK_RE.findall(shell)


def link_bundle(shell: str) -> str:
    """``shell`` with its stylesheet links replaced by one link to the bundle.

    The bundle link takes the first stylesheet link's place; the rest are
    dropped. A shell with no such links comes back unchanged.
    """
    seen = 0

    def _sub(match: re.Match) -> str:
        nonlocal seen
        seen += 1
        if seen > 1:
            return ""
        return f'  <link rel="stylesheet" href="/static/{BUNDLE_RELPATH}">\n'

    return _LINK_RE.sub(_sub, shell)


def build_bundle(static_dir: Path) -> Optional[str]:
    """The linked stylesheets of ``static_dir/index.html`` as one body.

    ``None`` when ``index.html`` links none. An unreadable sheet raises
    ``OSError``: serving a bundle that silently lacks one would restyle the page.
    """
    index = static_dir / "index.html"
    if not index.is_file():
        return None
    names = linked_stylesheets(index.read_text(encoding="utf-8"))
    if not names:
        return None
    parts = []
    for name in names:
        text = strip_comments((static_dir / name).read_text(encoding="utf-8"))
        if not text.endswith("\n"):
            text += "\n"
        parts.append(f"/* {name} */\n{text}")
    return "".join(parts)

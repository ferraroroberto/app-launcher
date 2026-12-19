"""Static gate: no reusable credential is read from, or put into, a URL.

A URL is kept in browser history, server and proxy logs and ``Referer``
headers, so the bearer and the passkey terminal token travel only in
headers; a URL that cannot carry one carries a single-use ticket from
``POST /api/auth/ticket`` (``src/auth/url_tickets.py``). This is the local
form of the scaffold's ``credential-from-url-query`` rule: the server half
finds a query read of a credential name, the page half a credential name set
on a URL.
"""

import re
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent.parent
STATIC = PROJECT_ROOT / "app" / "webapp" / "static"

# The bearer, the passkey terminal token and the common aliases for either.
_NAMES = r"(?:token|tt|access_token|auth|api_key|key)"
SERVER_READ = re.compile(rf"query_params\s*(?:\.get\(|\[)\s*['\"]{_NAMES}['\"]")
PAGE_WRITE = re.compile(
    rf"(?:\.set\(\s*['\"]{_NAMES}['\"]|['\"][?&]{_NAMES}=['\"]\s*\+)"
)


def _hits(paths, pattern):
    return [
        f"{path.relative_to(PROJECT_ROOT)}:{n}: {line.strip()}"
        for path in paths
        for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1)
        if pattern.search(line)
    ]


def test_no_route_reads_a_credential_from_the_query_string():
    paths = [*(PROJECT_ROOT / "src").rglob("*.py"), *(PROJECT_ROOT / "app").rglob("*.py")]
    assert _hits(paths, SERVER_READ) == []


def test_the_page_puts_no_credential_in_a_url():
    paths = [p for p in STATIC.rglob("*.js") if "_vendored" not in p.parts]
    assert _hits(paths, PAGE_WRITE) == []

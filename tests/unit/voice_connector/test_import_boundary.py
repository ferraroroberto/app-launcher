"""The voice connector reaches nothing in the launcher in this step: no module
of it imports a webapp router or a launcher client, and nothing on the
session-host's import path imports the connector."""

from __future__ import annotations

import ast
from pathlib import Path

from src.session_host_paths import session_host_import_closure

ROOT = Path(__file__).resolve().parents[3]
PACKAGES = (ROOT / "src" / "voice_connector", ROOT / "app" / "webapp" / "voice_connector")
# The only launcher-side module the connector may import is the pooled HTTP
# session, used to fetch Cloudflare's published keys.
FORBIDDEN_PREFIXES = ("app.webapp.routers", "app.webapp.main", "src.clients.session")


def _imports(path: Path):
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            yield from (alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            yield node.module


def test_connector_imports_no_router_or_launcher_client():
    offenders = [
        f"{path.relative_to(ROOT)}: {name}"
        for package in PACKAGES
        for path in package.glob("*.py")
        for name in _imports(path)
        if name.startswith(FORBIDDEN_PREFIXES)
    ]
    assert offenders == []


def test_connector_sources_name_no_launcher_route():
    for package in PACKAGES:
        for path in package.glob("*.py"):
            assert "/api/" not in path.read_text(encoding="utf-8"), path


def test_session_host_does_not_import_the_connector():
    closure = session_host_import_closure(ROOT)
    assert closure is not None, "the session-host import closure could not be read"
    assert not [p for p in closure if "voice_connector" in p]

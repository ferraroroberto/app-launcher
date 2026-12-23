"""The voice connector reaches the launcher only through its own client: no
module of it imports a webapp router or the session-host client, every route
it names is on its client's read or write list, no route that arms it or moves
its switches is on either, and nothing on the session-host's import path
imports the connector."""

from __future__ import annotations

import ast
from pathlib import Path

from src.session_host_paths import session_host_import_closure
from src.voice_connector.launcher import (
    READ_ROUTES,
    WRITE_ROUTES,
    is_read_route,
    is_write_route,
)

ROOT = Path(__file__).resolve().parents[3]
PACKAGES = (ROOT / "src" / "voice_connector", ROOT / "app" / "webapp" / "voice_connector")
# The connector reaches the webapp over HTTP (src/voice_connector/launcher.py),
# never by importing its routers or the session-host client.
FORBIDDEN_PREFIXES = ("app.webapp.routers", "app.webapp.main", "src.clients.session")
# The sibling-app client names other apps' routes (their manifests and
# capability paths), never the launcher's, so the launcher list does not apply.
APP_ROUTE_MODULES = ("app_capabilities.py",)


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
        for path in package.rglob("*.py")
        for name in _imports(path)
        if name.startswith(FORBIDDEN_PREFIXES)
    ]
    assert offenders == []


def _route_literals(path: Path):
    """Every string constant in ``path`` that starts a launcher route."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and node.value.startswith("/api/"):
            yield node.value


def test_connector_names_only_listed_routes():
    """Every launcher route the connector names is one its client may GET or
    POST."""
    allowed = READ_ROUTES + WRITE_ROUTES
    literals = [
        (path.relative_to(ROOT), literal)
        for package in PACKAGES
        for path in package.rglob("*.py")
        if path.name not in APP_ROUTE_MODULES
        for literal in _route_literals(path)
    ]
    assert literals
    for where, literal in literals:
        assert any(p.pattern.startswith("^" + literal.split("{")[0]) for p in allowed) or \
            any(p.match(literal) for p in allowed), (where, literal)


def test_no_route_can_arm_or_switch_the_connector():
    """The window and the switches are the owner's alone: no tool can reach them."""
    for path in ("/api/voice-connector/arm", "/api/voice-connector/disarm",
                 "/api/voice-connector/switch", "/api/voice-connector"):
        assert not is_read_route(path) and not is_write_route(path), path


def test_no_write_route_kills_or_bypasses_the_answer_sheet():
    """Kill and interrupt are never offered, and a chief answer goes through
    the sheet's own route, never the bare answered-marks one."""
    for path in ("/api/board/chief/answered", "/api/claude-code/sessions/abc/image",
                 "/api/board/sessions/abc/restart", "/api/board/answers/abc/retry",
                 "/api/board/answers/abc/dismiss"):
        assert not is_write_route(path), path


def test_session_host_does_not_import_the_connector():
    closure = session_host_import_closure(ROOT)
    assert closure is not None, "the session-host import closure could not be read"
    assert not [p for p in closure if "voice_connector" in p]

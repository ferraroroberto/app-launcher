"""Fail a run that changes the ``tests/`` tree it is running from.

A test that silently rewrites a tracked source file and still reports green is
worse than a failing test: a child process that resolves its own path wrongly can
truncate itself, and the tests in that file stop existing without any failure. So
every ``.py`` under ``tests/`` is fingerprinted at session start and re-checked at
finish. This is a whole-directory invariant rather than a fix for one helper,
because the class of bug is not specific to one.
"""

from __future__ import annotations

import sys
from collections.abc import Iterator
from pathlib import Path

_TESTS_DIR = Path(__file__).resolve().parent
_SKIP_DIRS = {"__pycache__", ".pytest_cache", "node_modules"}
_source_fingerprints: dict[Path, int] = {}


def _iter_test_sources() -> Iterator[Path]:
    for path in _TESTS_DIR.rglob("*.py"):
        if any(part in _SKIP_DIRS for part in path.relative_to(_TESTS_DIR).parts):
            continue
        yield path


def _fingerprint_test_sources() -> dict[Path, int]:
    """Map each test source to a cheap content fingerprint (CRC32 of its bytes).

    CRC32 rather than a cryptographic hash: this is corruption detection, not
    tamper detection, and it keeps the whole sweep well under a tenth of a
    second for ~200 files.
    """
    import zlib

    prints: dict[Path, int] = {}
    for path in _iter_test_sources():
        try:
            prints[path] = zlib.crc32(path.read_bytes())
        except OSError:
            continue
    return prints


def record() -> None:
    """Fingerprint the test sources as the session starts."""
    _source_fingerprints.update(_fingerprint_test_sources())


def check(session) -> None:
    """Fail the run if it mutated or deleted a test source it did not create."""
    if not _source_fingerprints:
        return
    after = _fingerprint_test_sources()
    changed = sorted(
        str(p.relative_to(_TESTS_DIR))
        for p, before in _source_fingerprints.items()
        if after.get(p) != before
    )
    strays = sorted(
        str(p.relative_to(_TESTS_DIR))
        for p in _TESTS_DIR.rglob("*.ready")
        if not any(part in _SKIP_DIRS for part in p.relative_to(_TESTS_DIR).parts)
    )
    if not changed and not strays:
        return
    lines = ["the tests/ tree changed while this run was in flight:"]
    for name in changed:
        lines.append(f"  modified/deleted: {name}")
    for name in strays:
        lines.append(f"  stray artifact:   {name}")
    # Two causes produce this, and the guard cannot tell them apart: a test that
    # wrote to a path it resolved wrongly, or someone editing a
    # test file while the suite ran. Say both rather than accuse the suite —
    # a guard that misattributes its own trigger trains people to ignore it.
    lines.append("")
    lines.append("Either a test wrote to a path it resolved wrongly, or a file was")
    lines.append("edited mid-run. If you were not editing, treat it as the former:")
    lines.append("  git status tests/   then   git checkout -- tests/")
    message = "\n".join(lines)
    # Print as well as fail: a non-zero exit status alone is easy to misread as
    # an ordinary test failure, and the actionable part is *which* file moved.
    print(f"\n❌ {message}", file=sys.stderr)
    session.exitstatus = 1

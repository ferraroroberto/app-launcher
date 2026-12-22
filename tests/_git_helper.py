"""The git runner for test setup, and the time budget of git-heavy tests.

A loaded Windows PC takes hundreds of milliseconds to start a process. A test
that starts git a hundred times then outruns pytest.ini's 120 s cap, and one
setup command can outrun ``run_git``'s 5 s default, with nothing wrong in the
code under test. Both limits here are longer, never absent: a hung git still
fails its test.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from src.git_utils import run_git_proc

GIT_TIMEOUT = 60.0
# ``pytestmark`` of a module whose tests start git dozens of times each.
GIT_HEAVY = pytest.mark.timeout(600)


def git(repo: Path, *args: str, author: tuple = ("t", "t@example.invalid")) -> str:
    """``git -C <repo> <args>`` for a test's own setup; its stdout, else the test fails."""
    proc = run_git_proc(repo, ["-c", f"user.name={author[0]}", "-c", f"user.email={author[1]}",
                               "-c", "commit.gpgSign=false", "-c", "core.autocrlf=false", *args],
                        timeout=GIT_TIMEOUT)
    assert proc is not None and proc.returncode == 0, (args, proc and proc.stderr)
    return proc.stdout.strip()

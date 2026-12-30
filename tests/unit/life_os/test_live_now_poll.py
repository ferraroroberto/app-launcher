"""Unit pin for the "Live now" poll restarting after Back (#3580).

Shells out to plain Node, in ``tests/js/live_now_poll.test.mjs``. Machines
without Node skip cleanly.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from src.subprocess_flags import NO_WINDOW

pytestmark = pytest.mark.skipif(
    shutil.which("node") is None, reason="Node.js is required"
)

_REPO_ROOT = Path(__file__).resolve().parents[3]


def test_live_now_reads_again_after_back_from_a_session():
    result = subprocess.run(
        ["node", str(_REPO_ROOT / "tests" / "js" / "live_now_poll.test.mjs")],
        cwd=_REPO_ROOT,
        capture_output=True,
        text=True,
        timeout=30,
        creationflags=NO_WINDOW,
    )
    assert result.returncode == 0, f"{result.stdout}\n{result.stderr}"
    assert "OK" in result.stdout

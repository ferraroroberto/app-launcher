"""Unit pin for a message's time label (issue #3083).

``shared/time-stamp.js``'s ``stampLabel`` against a fixed clock, shelled out to
plain Node (``tests/js/chat/time_stamp.test.mjs``). Machines without Node skip.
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


def test_time_stamp():
    result = subprocess.run(
        ["node", str(_REPO_ROOT / "tests" / "js" / "chat" / "time_stamp.test.mjs")],
        cwd=_REPO_ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
        creationflags=NO_WINDOW,
    )
    assert result.returncode == 0, f"{result.stdout}\n{result.stderr}"
    assert "OK" in result.stdout

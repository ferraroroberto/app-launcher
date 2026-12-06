"""Unit pin for the session snapshot's pure parts.

``app/webapp/static/snapshot/snapshot-model.js`` names the file, pairs a
decision card with its answer, rewrites theme selectors and writes the
Terminal view's text. Like ``test_automatic_fold``, this shells out to plain
Node to import the real ES module; machines without Node skip cleanly.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from src.subprocess_flags import NO_WINDOW

_REPO_ROOT = Path(__file__).resolve().parent.parent.parent.parent
_TEST_SCRIPT = _REPO_ROOT / "tests" / "js" / "session" / "snapshot_model.test.mjs"


@pytest.mark.skipif(shutil.which("node") is None, reason="Node.js is required")
def test_snapshot_name_pairing_theme_selectors_and_terminal_text():
    result = subprocess.run(
        ["node", str(_TEST_SCRIPT)],
        cwd=_REPO_ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
        creationflags=NO_WINDOW,
    )
    assert result.returncode == 0, (
        "snapshot-model.js failed its Node-side pin:\n"
        f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}"
    )
    assert "ok" in result.stdout

"""Unit pin for dictation's take feed (``shared/voice-take-feed.js``).

Recording starts before the streamed session opens, so the chunks recorded
meanwhile must be held in order and sent first once it opens, or taken back
whole for the single upload when it never does. Pinned without a browser in
plain Node (``tests/js/shared/voice_take_feed.test.mjs``); machines without
Node skip cleanly. The browser leg is ``tests/e2e/compose/test_voice_dictation.py``.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from src.subprocess_flags import NO_WINDOW

_REPO_ROOT = Path(__file__).resolve().parent.parent.parent.parent
_TEST_SCRIPT = _REPO_ROOT / "tests" / "js" / "shared" / "voice_take_feed.test.mjs"


@pytest.mark.skipif(shutil.which("node") is None, reason="Node.js is required")
def test_take_feed_holds_then_flushes_in_order() -> None:
    result = subprocess.run(
        ["node", str(_TEST_SCRIPT)],
        cwd=_REPO_ROOT,
        capture_output=True,
        text=True,
        timeout=30,
        creationflags=NO_WINDOW,
    )
    assert result.returncode == 0, (
        "voice-take-feed.js failed its Node-side pin:\n"
        f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}"
    )
    assert "ok" in result.stdout

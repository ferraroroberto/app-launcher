"""Unit pin for the dictation microphone picker's device list (``shared/mic-choices.js``).

Chrome's virtual ``default`` and ``communications`` entries must not be listed
twice, the device behind the default is marked, and blank names (permission not
granted yet) are told apart from named ones. Plain Node
(``tests/js/shared/mic_choices.test.mjs``); machines without Node skip cleanly.
The browser leg is ``tests/e2e/compose/test_mic_picker.py``.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from src.subprocess_flags import NO_WINDOW

_REPO_ROOT = Path(__file__).resolve().parent.parent.parent.parent
_TEST_SCRIPT = _REPO_ROOT / "tests" / "js" / "shared" / "mic_choices.test.mjs"


@pytest.mark.skipif(shutil.which("node") is None, reason="Node.js is required")
def test_microphone_choices() -> None:
    result = subprocess.run(
        ["node", str(_TEST_SCRIPT)],
        cwd=_REPO_ROOT,
        capture_output=True,
        text=True,
        timeout=30,
        creationflags=NO_WINDOW,
    )
    assert result.returncode == 0, (
        "mic-choices.js failed its Node-side pin:\n"
        f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}"
    )
    assert "ok" in result.stdout

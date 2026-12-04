"""The Board plan card's pure parts, in ``static/board/plan-steps.js`` and
``static/board/plan-gate-state.js``.

The test shells out to plain Node to import the real ES modules
(``tests/js/board/plan_gate.test.mjs``) and checks that every state
``board-plan-gate.css`` styles is a declared one. Machines without Node skip it.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from src.subprocess_flags import NO_WINDOW

_REPO_ROOT = Path(__file__).resolve().parents[3]
_TEST_SCRIPT = _REPO_ROOT / "tests" / "js" / "board" / "plan_gate.test.mjs"
_CSS = _REPO_ROOT / "app" / "webapp" / "static" / "styles" / "board-plan-gate.css"


@pytest.mark.skipif(shutil.which("node") is None, reason="Node.js is required")
def test_a_plan_card_offers_answers_only_on_an_answerable_picker() -> None:
    """Steps come from the plan's first list shape; only an answerable picker reads READY.

    state-machine-proof: board-plan-gate-ui
    """
    result = subprocess.run(
        ["node", str(_TEST_SCRIPT)],
        cwd=_REPO_ROOT,
        capture_output=True,
        text=True,
        timeout=30,
        creationflags=NO_WINDOW,
    )
    assert result.returncode == 0, (
        "plan card modules failed their Node-side pin:\n"
        f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}"
    )
    lines = result.stdout.splitlines()
    assert lines[-1] == "OK"
    states = json.loads(next(x for x in lines if x.startswith("STATES "))[len("STATES "):])
    styled = set(re.findall(r'\.board-plan-gate\[data-delivery="([a-z]+)"\]', _CSS.read_text(encoding="utf-8")))
    assert styled and styled <= set(states)

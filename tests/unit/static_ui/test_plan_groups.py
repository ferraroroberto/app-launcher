"""``src/board/cards/plan_groups.py`` groups the chief's plan exactly as the
Board's ``plan-buckets.js`` does: both run over one fixture under plain Node."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from src.board.cards import plan_groups
from src.subprocess_flags import NO_WINDOW

_REPO_ROOT = Path(__file__).resolve().parent.parent.parent.parent
_MODULE = _REPO_ROOT / "app" / "webapp" / "static" / "board" / "plan-buckets.js"

BACKLOG = [{"repo": "Demo-App", "number": n, "bucket": b} for n, b in enumerate(
    ["queued", "in_progress", "waiting", "blocked", "umbrella", "not_planned", "unknown"], start=1)]
ROWS = [{"repo": "demo-app", "ref": f"#{n}", "status": "queued"} for n in range(1, 8)] + [
    {"repo": "demo-app", "ref": "#1", "status": "parked"},
    {"repo": "", "ref": "demo-app#90", "status": "Merged"},
    {"repo": "demo-app", "ref": "#91", "status": "queued"},
    {"repo": "demo-app", "ref": "epic", "status": "queued"},
]

_SCRIPT = """
import {{ bucketIndex, groupPlanRows }} from {module};
const groups = groupPlanRows({rows}, bucketIndex({backlog}));
console.log(JSON.stringify(groups));
"""


@pytest.mark.skipif(shutil.which("node") is None, reason="Node.js is required")
def test_python_groups_rows_as_the_board_does(tmp_path):
    script = tmp_path / "groups.mjs"
    script.write_text(_SCRIPT.format(module=json.dumps(_MODULE.as_uri()), rows=json.dumps(ROWS),
                                     backlog=json.dumps(BACKLOG)), encoding="utf-8")
    result = subprocess.run(["node", str(script)], capture_output=True, text=True, timeout=30,
                            creationflags=NO_WINDOW)
    assert result.returncode == 0, result.stderr
    board = json.loads(result.stdout)
    # The card draws every group it has no name for under "Other".
    named = {name for name, _heading in plan_groups.CARD_GROUPS}
    expected: dict = {name: [] for name in named}
    for key, rows in board.items():
        expected[key if key in named else plan_groups.OTHER] += rows
    ours = plan_groups.group_rows(ROWS, plan_groups.bucket_index(BACKLOG))
    order = lambda rows: sorted(rows, key=lambda r: r["ref"])  # noqa: E731
    assert {k: order(v) for k, v in ours.items()} == {k: order(v) for k, v in expected.items()}

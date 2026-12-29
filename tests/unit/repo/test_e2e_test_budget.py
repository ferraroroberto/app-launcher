"""The e2e suite stays at its declared ``[e2e] test_budget``.

``/e2e``'s budget step only reports an over-budget suite; this is the check that
fails the build. The budget is a ratchet, so it must equal the collected node
count: more nodes than declared means the suite regrew, fewer means the number
is stale headroom that a later addition could hide in. Either way the fix is in
``.fleet.toml``, and raising it needs a written reason beside the number.

The count is the whole suite, the gate's slice and the Mac nightly's together:
``pytest --collect-only`` over ``tests/e2e`` after ``tests/e2e/conftest.py`` has
deselected the WebKit nodes that do not carry ``iphone``. A collection that
fails, or whose summary line cannot be read, is a failure, never a pass.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
import tomllib
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from src.subprocess_flags import NO_WINDOW

_REPO = Path(__file__).resolve().parents[3]
# "645/852 tests collected (207 deselected)": the first number is what a run selects.
_COLLECTED = re.compile(r"^(\d+)(?:/\d+)? tests? collected", re.MULTILINE)


def _fleet_toml() -> dict:
    return tomllib.loads((_REPO / ".fleet.toml").read_text(encoding="utf-8"))


def _declared_budget() -> int:
    budget = _fleet_toml()["e2e"]["test_budget"]
    assert isinstance(budget, int) and budget > 0, f"[e2e] test_budget must be a positive integer, got {budget!r}"
    return budget


def _collected_nodes(*args: str) -> set[str]:
    # An inherited xdist worker id would make the child act as a worker.
    env = {k: v for k, v in os.environ.items() if not k.startswith("PYTEST_XDIST")}
    env["PYTHONUTF8"] = "1"
    proc = subprocess.run(
        [sys.executable, "-m", "pytest", "--collect-only", "-q", "-p", "no:cacheprovider", *args],
        cwd=_REPO,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=110,
        creationflags=NO_WINDOW,
    )
    match = _COLLECTED.search(proc.stdout)
    assert proc.returncode == 0 and match, (
        f"e2e collection did not establish a node count (exit {proc.returncode}):\n"
        f"{proc.stdout[-1500:]}\n{proc.stderr[-1500:]}"
    )
    nodes = {line for line in proc.stdout.splitlines() if line.startswith("tests/e2e/") and "::" in line}
    assert len(nodes) == int(match.group(1)), f"read {len(nodes)} node ids, pytest counted {match.group(1)}"
    return nodes


@pytest.mark.windows_only
def test_e2e_node_count_equals_the_declared_budget() -> None:
    budget, nodes = _declared_budget(), len(_collected_nodes("tests/e2e"))
    assert nodes <= budget, (
        f"tests/e2e collects {nodes} nodes, over the [e2e] test_budget of {budget} in .fleet.toml. "
        "Fold the new test onto an existing same-setup one; raise the budget only with a written reason beside it."
    )
    assert nodes >= budget, (
        f"tests/e2e collects {nodes} nodes, under the [e2e] test_budget of {budget}. "
        f"Lower test_budget to {nodes} in .fleet.toml so the freed headroom cannot be spent."
    )


@pytest.mark.windows_only
def test_the_gate_and_the_mac_nightly_together_run_every_node() -> None:
    """A WebKit test the gate leaves out must be one the nightly's own arguments select."""
    nightly_args = [*_fleet_toml()["ci"]["nightly"]["e2e"], "--browser", "webkit", "-m", "not windows_only"]
    with ThreadPoolExecutor(3) as pool:
        whole, gate, nightly = pool.map(
            lambda args: _collected_nodes(*args),
            (["tests/e2e"], ["tests/e2e", "--merge-path"], nightly_args),
        )
    moved = whole - gate
    assert moved, "--merge-path left nothing to the nightly"
    assert moved <= nightly, f"neither the gate nor the nightly runs: {sorted(moved - nightly)}"
    assert {n for n in whole if "[chromium" in n} <= gate, "--merge-path dropped a Chromium test"

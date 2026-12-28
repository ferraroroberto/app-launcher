"""Run the gate's unit passes as one recorded run, with one ledger row per test module.

``scripts/unit_ledger.py run`` wraps one command, and the unit phase is two pytest passes: the
``pytest-xdist`` workers, then the tests marked ``serial``. xdist spreads a module's tests over the
workers, so the unit reporter writes several rows for that module, and the ledger reads a module with a
red row and a green row on one tree as a flake. The rows are folded into one per module here, before the
wrapper records them.

    python -m scripts.run_unit_passes <pytest args> [--then <pytest args>]

Exits with the first pass that failed. A later pass that collects nothing (pytest exit 5) is not a
failure.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

from scripts.unit_ledger import FAIL, PASS, SKIP, UNIT_REPORT_ENV
from src.subprocess_flags import NO_WINDOW

SEPARATOR = "--then"
NOTHING_COLLECTED = 5


def split_passes(argv: list[str]) -> list[list[str]]:
    """The pytest argument list of each pass."""
    passes: list[list[str]] = [[]]
    for arg in argv:
        if arg == SEPARATOR:
            passes.append([])
        else:
            passes[-1].append(arg)
    return passes


def merge_rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """One row per unit: red if any part was red, else green if any part was green, else skipped."""
    merged: dict[str, dict[str, Any]] = {}
    for row in rows:
        unit = str(row.get("unit"))
        into = merged.get(unit)
        if into is None:
            merged[unit] = dict(row)
            continue
        statuses = {into.get("status"), row.get("status")}
        into["status"] = FAIL if FAIL in statuses else PASS if PASS in statuses else SKIP
        into["seconds"] = round((into.get("seconds") or 0) + (row.get("seconds") or 0), 3)
        output = "\n".join(str(part) for part in (into.get("output"), row.get("output")) if part)
        if output:
            into["output"] = output
    return list(merged.values())


def merge_report(path: Path) -> None:
    """Rewrite the unit report with one row per unit; a half-written line is dropped."""
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return  # no unit reported: the wrapper says so itself
    rows: list[dict[str, Any]] = []
    for line in text.splitlines():
        try:
            rows.append(json.loads(line))
        except ValueError:
            continue
    # runtime-write-exempt: the wrapper's temp report, named by its env var
    path.write_text("".join(json.dumps(r) + "\n" for r in merge_rows(rows)), encoding="utf-8")


def run_passes(passes: list[list[str]]) -> int:
    for index, args in enumerate(passes):
        if index:
            print("==> pytest (non-e2e serial pass, tests marked serial, after the workers)...", flush=True)  # logging-not-print-exempt: gate console output
        # subprocess-timeout-exempt: the gate's own test run; pytest.ini caps each test
        code = subprocess.run([sys.executable, "-m", "pytest", *args], creationflags=NO_WINDOW, check=False).returncode
        if code != 0 and not (index and code == NOTHING_COLLECTED):
            return code
    return 0


def main(argv: list[str]) -> int:
    code = run_passes(split_passes(argv))
    report = os.environ.get(UNIT_REPORT_ENV)
    if report:
        merge_report(Path(report))
    return code


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

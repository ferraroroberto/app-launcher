"""Run the gate's unit passes and record them in the unit ledger as one run, one row per test module.

The unit phase is two pytest passes: the ``pytest-xdist`` workers, then the tests marked ``serial``.
xdist spreads a module's tests over the workers, so the unit reporter writes several rows for that
module, and the ledger reads a module with a red row and a green row on one tree as a flake. The rows are
folded into one per module here, before they are recorded.

The passes are recorded through ``unit_ledger``'s functions, not its ``run`` command: that command starts
its child with no standard handles, which on Windows drops everything pytest prints.

    run_unit_passes <ledger> <run id> <pytest args> [--then <pytest args>]

Exits with the first pass that failed. A later pass that collects nothing (pytest exit 5) is not a
failure. A ledger that could not be written never changes the exit code: the ratchet that reads it
reports the run as not confirmed.
"""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

from scripts.unit_ledger import (
    FAIL,
    PASS,
    SKIP,
    UNITS_FILE,
    record_run,
    tree_hash,
    unit_env,
)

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
        return  # no unit reported: the recorded run says so itself
    rows: list[dict[str, Any]] = []
    for line in text.splitlines():
        try:
            rows.append(json.loads(line))
        except ValueError:
            continue
    # runtime-write-exempt: this run's own temp report
    path.write_text("".join(json.dumps(r) + "\n" for r in merge_rows(rows)), encoding="utf-8")


def run_passes(passes: list[list[str]], env: dict[str, str]) -> int:
    for index, args in enumerate(passes):
        if index:
            print("==> pytest (non-e2e serial pass, tests marked serial, after the workers)...", flush=True)  # logging-not-print-exempt: gate console output
        # No creation flags: the passes write to the gate's own console or redirected file.
        # subprocess-timeout-exempt: the gate's own test run; pytest.ini caps each test
        code = subprocess.run([sys.executable, "-m", "pytest", *args], env=env, check=False).returncode  # no-window-exempt: a hidden console would drop the test output
        if code != 0 and not (index and code == NOTHING_COLLECTED):
            return code
    return 0


def main(argv: list[str]) -> int:
    ledger, run_id, *rest = argv
    wtree = tree_hash(Path.cwd())
    with tempfile.TemporaryDirectory(prefix="unit_passes_") as folder:
        started = time.monotonic()
        code = run_passes(split_passes(rest), unit_env(Path(folder), wtree))
        try:
            merge_report(Path(folder) / UNITS_FILE)
            written = record_run(Path(folder), Path(ledger), label="gate", wtree=wtree, exit_code=code,
                                 seconds=time.monotonic() - started, run_id=run_id)
        except OSError as exc:
            print(f"UNIT_LEDGER=not_recorded reason={type(exc).__name__}")  # logging-not-print-exempt: gate console output
            return code
    print(f"UNIT_LEDGER=recorded run_id={run_id} units={written}" if written  # logging-not-print-exempt: gate console output
          else "UNIT_LEDGER=not_recorded reason=no unit was reported")
    return code


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

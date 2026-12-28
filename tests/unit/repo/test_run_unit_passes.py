"""The gate's unit passes reach the run ledger as one row per test module."""

from __future__ import annotations

from scripts.run_unit_passes import merge_rows, split_passes


def test_a_module_split_across_workers_and_passes_is_one_unit() -> None:
    rows = [
        {"unit": "tests/a.py", "status": "pass", "seconds": 1.0},
        {"unit": "tests/b.py", "status": "skip", "seconds": 0.1},
        {"unit": "tests/a.py", "status": "fail", "seconds": 2.0, "output": "boom"},
        {"unit": "tests/b.py", "status": "pass", "seconds": 0.2},
    ]
    assert merge_rows(rows) == [
        {"unit": "tests/a.py", "status": "fail", "seconds": 3.0, "output": "boom"},
        {"unit": "tests/b.py", "status": "pass", "seconds": 0.3},
    ]
    assert split_passes(["-n", "6", "--then", "-m", "serial"]) == [["-n", "6"], ["-m", "serial"]]

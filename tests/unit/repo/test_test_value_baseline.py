"""The test value baseline names every test module the gate records.

The gate runs the `new-test-value` rule alone, which reads "new" as "absent from the baseline at the
merge base". A module merged without its entry would be judged new again in every later change, so its
entry ships with it.
"""

from __future__ import annotations

import json
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]


def test_every_recorded_test_module_has_a_baseline_entry() -> None:
    units = json.loads((REPO_ROOT / ".ratchets" / "test-value.json").read_text(encoding="utf-8"))["units"]
    tests = REPO_ROOT / "tests"
    modules = {
        p.relative_to(REPO_ROOT).as_posix()
        for p in tests.rglob("test_*.py")
        if p.relative_to(tests).parts[0] not in ("e2e", "fixtures")  # neither is in the recorded run
    }
    missing = sorted(modules - set(units))
    assert not missing, (
        f"no entry in .ratchets/test-value.json for {', '.join(missing)}: run the gate once, then "
        "`python -m fleet_ratchets.test_value_ratchet --update-baseline --allow-additions --ledger <ledger>` "
        "(docs/ratchets/testing/test-value-ratchet.md)"
    )

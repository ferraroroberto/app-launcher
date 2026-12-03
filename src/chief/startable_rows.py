"""Can any queued plan row start? Asked of fleet-config's drain rule.

Run as a script by fleet-config's venv python (:mod:`src.chief.startable`),
never imported by the app: ``startable_rows.py <skills/_lib> <plan file>``,
with ``{"chief_sid", "cards"}`` on stdin. It prints one line,
``STARTABLE=<yes|no|unknown> <why>``, and writes nothing.

Every condition is fleet-config's own function, so the fallback wake and
``chief_ops.py drain`` cannot disagree about a row. A row with no brief is not
held: drain leaves it alone, but the chief can write one and dispatch it.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any, List, Optional, Set, Tuple

#: The only answers that hold a row. Any other wording from fleet-config is
#: unknown, and an unknown rings.
_UNMET_AFTER = ("(not merged)", "(lane live)")
_CLOSED = "issue-closed"
_LABELLED = "label-"


def row_verdict(drain: Any, row: Any, doc: Any, busy: Set[str]) -> Tuple[Optional[bool], str]:
    """``(startable, why it is not)``; ``None`` when it cannot be established."""
    unmet = drain.unmet_after(row["after"], doc, busy) if row.get("after") else None
    if unmet is not None:
        return (False if unmet.endswith(_UNMET_AFTER) else None), f"after {unmet}"
    if row["repo"].lower() in busy:
        return False, "repo-busy"
    skip = drain.live_state_skip(row)
    if skip is None:
        return True, ""
    held = skip == _CLOSED or skip.startswith(_LABELLED)
    return (False if held else None), skip


def plan_verdict(drain: Any, doc: Any, busy: Set[str]) -> Tuple[str, str]:
    """``("yes"|"no"|"unknown", why)`` over every queued row, stopping at the
    first startable one so no further GitHub read is spent."""
    held: List[str] = []
    unknown: List[str] = []
    for row in drain.queued_rows(doc):
        ref = f"{row['repo']}{row['ref']}"
        startable, why = row_verdict(drain, row, doc, busy)
        if startable:
            return "yes", ref
        (unknown if startable is None else held).append(f"{ref} {why}")
    if unknown:
        return "unknown", "; ".join(unknown)
    return "no", "; ".join(held) or "no queued row"


def main(argv: List[str]) -> None:
    lib, plan_file = argv
    # This script's own folder must not shadow fleet-config's modules.
    sys.path[0] = lib
    import chief_managed
    import chief_plan

    from chief import drain, rails

    seen = json.load(sys.stdin)
    doc = chief_plan.load(Path(plan_file))
    ask = drain.covering_ask(doc)
    if ask:
        verdict, why = "no", f"the open {ask} ask covers the free slot"
    else:
        # The chief's own card never holds a repo, as when drain runs inside it.
        managed, _ = chief_managed.read_marks()
        busy = set(rails.repo_occupancy(
            {"claude_turn": seen["cards"]}, exclude_sid=seen["chief_sid"], managed=managed))
        verdict, why = plan_verdict(drain, doc, busy)
    sys.stdout.write(f"STARTABLE={verdict} {' '.join(why.split())}\n")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main(sys.argv[1:])

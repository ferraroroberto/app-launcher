"""Which queued rows would fleet-config's drain start next, and what holds each?

Run as a script by fleet-config's venv python (:mod:`src.chief.lanes.next_start`),
never imported by the app: ``next_start_rows.py <skills/_lib> <plan file>``, with
``{"cards", "settings"}`` on stdin and the chief's session id in the launcher's
own session variable, so fleet-config leaves the chief out as it does when drain
runs inside the chief. It prints one ``NEXT={json}`` line and writes nothing.

Every condition is fleet-config's own function. A row the walk would start is
recorded as the chief-managed mark a real dispatch leaves, so the lane counts
the next row is judged by rise exactly as they do in a drain pass.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Set, Tuple

_AFTER = re.compile(r"^after-unmet \((\S+) \((.*)\)\)$")
_NO_LANE = "no-lane:"

Picked = Tuple[Dict[str, Any], Optional[str]]


def skip_facts(reason: str, repo: str) -> Dict[str, Any]:
    """Drain's skip reason as data: ``lane`` | ``merge`` | ``other``."""
    if reason == "repo-busy":
        return {"kind": "lane", "repo": repo}
    match = _AFTER.match(reason)
    if match and match.group(1).startswith(_NO_LANE):
        return {"kind": "lane", "repo": match.group(1)[len(_NO_LANE):]}
    if match and match.group(2) == "not merged":
        return {"kind": "merge", "ref": match.group(1)}
    return {"kind": "other", "text": reason}


def hold_facts(admission: Any, hold: str, settings: Mapping[str, Any]) -> Dict[str, Any]:
    """An admission hold as data: ``heavy`` | ``cpu`` | ``memory`` | ``unknown``.
    The load is admission's own cached reading, the one the hold was judged by."""
    if admission.is_unreadable(hold):
        return {"kind": "unknown", "text": hold}
    if "heavy slots full" in hold:
        return {"kind": "heavy"}
    load = admission.read_load()
    cpu_max, free_min, _ = admission.thresholds(settings)
    if load.cpu_pct > cpu_max:
        return {"kind": "cpu", "value": load.cpu_pct, "limit": cpu_max}
    return {"kind": "memory", "value": load.free_gb, "limit": free_min}


def walk(drain: Any, doc: Dict[str, Any], known: Set[str], columns: Dict[str, Any], settings: Dict[str, Any],
         managed: Mapping[str, Any], free: int, stamp: Dict[str, str],
         ) -> Tuple[List[Picked], Optional[Tuple[str, str]]]:
    """``(rows, first skip)`` in plan order: at most ``free`` rows, each with the
    admission hold on it (``None`` starts now), and the ``(reason, repo)`` of the
    first row a rule left out. A repo appears once: a row that would start takes
    the place of an earlier one in its repo that admission holds. ``stamp`` is
    the time field of a mark made now."""
    busy = drain._busy_repos(columns)
    marks = dict(managed)
    starting: Dict[str, Tuple[int, Dict[str, Any], Optional[str]]] = {}
    held: Dict[str, Tuple[int, Dict[str, Any], Optional[str]]] = {}
    skipped: Optional[Tuple[str, str]] = None
    for index, row in enumerate(drain.queued_rows(doc)):
        if len(starting) >= free:
            break
        reason = drain.row_skip(row, doc, known, busy)
        if reason is not None:
            skipped = skipped or (reason, row["repo"])
            continue
        repo = row["repo"].lower()
        hold = drain._admission_hold(row, doc, columns, settings, marks)
        if hold is not None:
            held.setdefault(repo, (index, row, hold))
            continue
        starting[repo] = (index, row, None)
        held.pop(repo, None)
        busy.add(repo)
        marks[f"next:{row['repo']}{row['ref']}"] = {
            "repo": row["repo"], "number": int(row["ref"][1:]), "weight": row.get("weight"), **stamp}
    waiting = list(held.values())[:free - len(starting)]
    picked = sorted([*starting.values(), *waiting], key=lambda item: item[0])
    return [(row, hold) for _, row, hold in picked], skipped


def awaited(chief_plan: Any, rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """The issues the rows' ``after`` conditions name, so one read covers them too."""
    refs = {token for row in rows for token in str(row.get("after") or "").split()
            if not token.startswith(_NO_LANE)}
    return [{"repo": repo, "ref": ref} for repo, ref in map(chief_plan.split_ref, sorted(refs))]


def read_next(plan_file: Path, cards: List[Dict[str, Any]], settings: Dict[str, Any]) -> Dict[str, Any]:
    """The whole answer; ``{"error": why}`` when a fact it rests on is unreadable."""
    import chief_managed
    import chief_plan
    import startable_rows
    from chief.drain import drain
    from fleet_core import state_rows

    from chief import admission, dispatch, launcher, rails

    columns = {"claude_turn": cards}
    managed, why = chief_managed.read_marks()
    cap, managed_sids, scope_error = dispatch._worker_cap_inputs(settings)
    if managed is None or scope_error:
        return {"error": scope_error or why}
    lanes = rails.alive_worker_count(columns, exclude_sid=rails.caller_session_id(), managed_sids=managed_sids)
    free = max(cap - lanes, 0)
    answer: Dict[str, Any] = {"lanes": lanes, "cap": cap, "free": free, "rows": [], "skip": None}
    if free == 0:
        return answer
    doc = chief_plan.load(plan_file)
    known = {ref.lower() for ref in drain.load_ledger(drain.ledger_file())}
    # The plan is walked as the last drain settled it: settling it again costs a string of GitHub
    # reads, and a row that closed since is still left out by its own live state.
    queued = drain.queued_rows(doc)
    startable_rows.serve_issue_states(
        launcher, startable_rows.read_issue_states(launcher, queued + awaited(chief_plan, queued)))
    stamp = {chief_managed.STAMP_FIELD: state_rows.iso_z(state_rows.utc_now())}
    rows, skipped = walk(drain, doc, known, columns, settings, managed, free, stamp)
    answer["rows"] = [{"repo": row["repo"], "number": int(row["ref"][1:]), "title": row.get("title") or "",
                       "hold": None if hold is None else hold_facts(admission, hold, settings)}
                      for row, hold in rows]
    answer["skip"] = None if skipped is None else skip_facts(*skipped)
    return answer


def main(argv: List[str]) -> None:
    lib, plan_file = argv
    seen = json.load(sys.stdin)
    # fleet-config's modules first; this folder stays behind them for startable_rows.
    sys.path.insert(0, lib)
    try:
        answer = read_next(Path(plan_file), seen["cards"], seen["settings"])
    except (ValueError, OSError) as exc:
        answer = {"error": str(exc)}
    sys.stdout.write(f"NEXT={json.dumps(answer)}\n")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main(sys.argv[1:])

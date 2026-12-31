"""Can any queued plan row start? Asked of fleet-config's drain rule.

Run as a script by fleet-config's venv python (:mod:`src.chief.lanes.startable`),
never imported by the app: ``startable_rows.py <skills/_lib> <plan file>``,
with ``{"chief_sid", "cards", "settings"}`` on stdin. It prints one line,
``STARTABLE=<yes|no|unknown> <why>``, and writes nothing.

Every condition is fleet-config's own function, so the fallback wake and
``chief_ops.py drain`` cannot disagree about a row. A row with no brief is not
held: drain leaves it alone, but the chief can write one and dispatch it.
Admission (``chief/admission.py``) is asked as dispatch asks it: past the
live-lane limit it holds heavy work, and light work on a busy machine. It is
asked first, so a held plan costs one batched issue read rather than one per
row. A machine reading or threshold it cannot take is unknown, not held.
"""

from __future__ import annotations

import functools
import json
import re
import subprocess
import sys
from argparse import Namespace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional, Set, Tuple

#: The only answers that hold a row. Any other wording from fleet-config is
#: unknown, and an unknown rings.
_UNMET_AFTER = ("(not merged)", "(lane live)")
_CLOSED = "issue-closed"
_LABELLED = "label-"
#: A repo name that is safe inside a GraphQL string literal.
_REPO_NAME = re.compile(r"^[A-Za-z0-9_.-]+$")

Verdict = Tuple[Optional[bool], str]


class Admission:
    """Whether admission lets a lane join ``lanes`` live ones, asked as
    dispatch asks it. One machine reading serves the whole probe."""

    def __init__(self, rule: Any, dispatch: Any, lanes: Optional[int], lanes_error: str,
                 settings: Mapping[str, Any]) -> None:
        self._rule, self._dispatch = rule, dispatch
        self._lanes, self._lanes_error, self._settings = lanes, lanes_error, settings
        self._readings: List[Any] = []

    def _load(self) -> Any:
        self._readings.append(self._rule.read_load())
        return self._readings[-1]

    def _ask(self, weight: Callable[[], Tuple[str, str]]) -> Verdict:
        if self._lanes is None:
            return None, f"admission unknown (live lanes: {self._lanes_error})"
        refusal, _ = self._rule.refusal(self._lanes, weight, self._settings, self._load)
        if refusal is None:
            return True, ""
        prefix = self._rule.WAIT_PREFIX
        why = refusal[len(prefix):] if refusal.startswith(prefix) else refusal
        if self._rule.thresholds(self._settings)[2] or any(r.error for r in self._readings):
            return None, f"admission unknown ({why})"
        return False, f"admission ({why})"

    def light(self, light: str) -> Verdict:
        """The answer for a light lane: when even that waits, every row does."""
        return self._ask(lambda: (light, "probe"))

    def row(self, row: Dict[str, Any]) -> Verdict:
        """The answer for this row: its own weight, else dispatch's default."""
        args = Namespace(weight=row.get("weight"), repo=row["repo"], number=int(row["ref"][1:]))
        brief = self._rule.brief_text(row.get("brief"))
        return self._ask(lambda: self._dispatch._lane_weight(args, brief))


def live_lanes(rails: Any, dispatch: Any, columns: Dict[str, Any], chief_sid: Optional[str],
               managed: Optional[Mapping[str, Any]], settings: Mapping[str, Any]) -> Tuple[Optional[int], str]:
    """``(lanes, error)``: the live lanes dispatch would count, ``None`` when
    its cap scope or the chief-managed marks cannot be read."""
    _, managed_sids, scope_error = dispatch._worker_cap_inputs(dict(settings))
    if scope_error or managed is None:
        return None, scope_error or "chief-managed marks unreadable"
    alive = rails.alive_worker_count(columns, exclude_sid=chief_sid, managed_sids=managed_sids)
    # A lane still spawning is not on the Board yet, so the in-flight marks count it too.
    in_flight = rails.chief_lanes_in_flight(columns, managed, chief_sid, datetime.now(timezone.utc))
    return max(alive, len(in_flight)), ""


def read_issue_states(launcher: Any, rows: List[Dict[str, Any]]) -> Dict[Tuple[str, int], Dict[str, Any]]:
    """Every row's issue state and labels in one GraphQL read, keyed
    ``(repo lowercased, number)`` in ``launcher.fetch_issue_state``'s shape;
    an issue the read could not return is left out, for the per-issue read."""
    wanted: Dict[str, Set[int]] = {}
    for row in rows:
        if _REPO_NAME.match(row["repo"]) and row["ref"][1:].isdigit():
            wanted.setdefault(row["repo"], set()).add(int(row["ref"][1:]))
    if not wanted:
        return {}
    fields = "number title state updatedAt labels(first: 100) { nodes { name } }"
    repos = list(wanted)
    query = " ".join(
        f'r{i}: repository(owner: "{launcher.DEFAULT_OWNER}", name: "{repo}") {{ '
        + " ".join(f"i{n}: issue(number: {n}) {{ {fields} }}" for n in sorted(wanted[repo])) + " }"
        for i, repo in enumerate(repos))
    res = launcher.git_run.run_gh(["api", "graphql", "-f", f"query={{ {query} }}"], stdin=subprocess.DEVNULL)
    try:
        data = json.loads(res.stdout or "{}").get("data") or {}
    except ValueError:
        return {}
    states: Dict[Tuple[str, int], Dict[str, Any]] = {}
    for i, repo in enumerate(repos):
        for issue in (data.get(f"r{i}") or {}).values():
            if isinstance(issue, dict) and isinstance(issue.get("number"), int):
                labels = (issue.get("labels") or {}).get("nodes") or []
                states[(repo.lower(), issue["number"])] = {**issue, "labels": labels, "repo": repo}
    return states


def serve_issue_states(launcher: Any, states: Dict[Tuple[str, int], Dict[str, Any]]) -> None:
    """Point fleet-config's per-issue reader at ``states`` first, and read
    each issue at most once: the live-state check and the weight default
    both ask for the same issue."""
    read = launcher.fetch_issue_state

    @functools.lru_cache(maxsize=None)
    def fetch_issue_state(repo: str, number: int, owner: str = launcher.DEFAULT_OWNER) -> Dict[str, Any]:
        hit = states.get((repo.lower(), number)) if owner == launcher.DEFAULT_OWNER else None
        return dict(hit, repo=repo) if hit else read(repo, number, owner)

    launcher.fetch_issue_state = fetch_issue_state


def row_verdict(drain: Any, row: Any, doc: Any, busy: Set[str],
                admit: Optional[Admission] = None) -> Verdict:
    """``(startable, why it is not)``; ``None`` when it cannot be established.
    Admission is asked first: a row it holds needs no ``after`` reads."""
    if admit is not None:
        admitted, why = admit.row(row)
        if admitted is not True:
            return admitted, why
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


def plan_verdict(drain: Any, doc: Any, busy: Set[str], admit: Optional[Admission] = None) -> Tuple[str, str]:
    """``("yes"|"no"|"unknown", why)`` over every queued row, stopping at the
    first startable one so no further GitHub read is spent."""
    held: List[str] = []
    unknown: List[str] = []
    for row in drain.queued_rows(doc):
        ref = f"{row['repo']}{row['ref']}"
        startable, why = row_verdict(drain, row, doc, busy, admit)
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
    from chief.drain import drain

    from chief import admission, dispatch, launcher, rails

    seen = json.load(sys.stdin)
    doc = chief_plan.load(Path(plan_file))
    ask = drain.covering_ask(doc)
    if ask:
        verdict, why = "no", f"the open {ask} ask covers the free slot"
    else:
        # The chief's own card never holds a repo, as when drain runs inside it.
        managed, _ = chief_managed.read_marks()
        columns = {"claude_turn": seen["cards"]}
        busy = set(rails.repo_occupancy(columns, exclude_sid=seen["chief_sid"], managed=managed))
        settings = seen.get("settings") or {}
        lanes, lanes_error = live_lanes(rails, dispatch, columns, seen["chief_sid"], managed, settings)
        admit = Admission(admission, dispatch, lanes, lanes_error, settings)
        light, why = admit.light(chief_plan.LIGHT)
        if light is True:
            serve_issue_states(launcher, read_issue_states(launcher, drain.queued_rows(doc)))
            verdict, why = plan_verdict(drain, doc, busy, admit)
        else:
            # Past the limit heavy work waits too, so no row needs its own GitHub reads.
            verdict, why = ("unknown" if light is None else "no"), f"every queued row: {why}"
    sys.stdout.write(f"STARTABLE={verdict} {' '.join(why.split())}\n")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main(sys.argv[1:])

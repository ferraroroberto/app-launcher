"""The open findings of each repo's ``design-review`` issue, read from its body.

fleet-config's ``skills/_lib/design_review/filing.py`` writes the issue: one
checklist line per finding under "Findings" and "Uncatalogued (judgment)",
ticked or tagged ``_(fixed …)_`` once handled. This reads those lines and never
writes. A body it cannot read is ``unknown``, never an empty list.
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional

LABEL = "design-review"
OK = "ok"
UNKNOWN = "unknown"

_SECTIONS = ("findings", "uncatalogued (judgment)")
_LINE = re.compile(r"^- \[ \] \*\*(?P<id>[^*]+)\*\* \((?P<severity>P\d)[^)]*\) — (?P<rest>.+)$")
_SCREENS = re.compile(r"(\d+) screens?\b")
_WORST = re.compile(r"\bworst ([\w.-]+)")
_SUMMARY_MAX = 200
_NOTE_MAX = 300


def _clip(text: str, limit: int) -> str:
    flat = " ".join(str(text or "").split())
    return flat if len(flat) <= limit else flat[:limit].rsplit(" ", 1)[0] + "…"


def _finding(match: "re.Match[str]") -> Dict[str, Any]:
    title, _, detail = match["rest"].partition(" — ")
    detail = detail.split(" · ", 1)[0]
    screens = _SCREENS.search(detail)
    worst = _WORST.search(detail)
    return {
        "rule": match["id"].strip(),
        "severity": match["severity"],
        "summary": _clip(title, _SUMMARY_MAX),
        "screens": int(screens[1]) if screens else None,
        "worst_screen": worst[1] if worst else None,
    }


def open_findings(body: str) -> Optional[List[Dict[str, Any]]]:
    """The unticked, unfixed findings; ``None`` when the body has no Findings section."""
    found: List[Dict[str, Any]] = []
    section, seen = "", False
    for line in str(body or "").splitlines():
        if line.startswith("## "):
            section = line[3:].strip().lower()
            seen = seen or section == _SECTIONS[0]
            continue
        match = _LINE.match(line.strip()) if section in _SECTIONS else None
        if match and "_(fixed" not in line:
            found.append(_finding(match))
    return found if seen else None


def repo_entry(issue: Dict[str, Any]) -> Dict[str, Any]:
    """One repo's design-review issue with its open findings and latest comment."""
    findings = open_findings(issue.get("body") or "")
    note = issue.get("note")
    return {
        "repo": issue["repo"], "number": issue["number"], "url": issue.get("url"),
        "state": UNKNOWN if findings is None else OK,
        "findings": UNKNOWN if findings is None else findings,
        "note": _clip(note, _NOTE_MAX) if note else None,
        "noted_at": issue.get("noted_at") if note else None,
    }

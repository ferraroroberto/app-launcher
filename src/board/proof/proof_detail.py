"""One issue or PR's proof, as plain values: the judge's stored verdict, the
owner's own answers on it, and the proof report's words and screenshots.

Read-only: it reads the verdict store (:mod:`.proof_verdicts`), the repo's
``.proof`` folder (:mod:`.proof_reports`) and the owner-check marks, and never
judges, marks or writes anything.

Nothing missing reads as a pass: no verdict is ``not judged`` with why, no
report is ``no proof``, and a source that could not be read is ``unknown``.
"""

from __future__ import annotations

import json
import logging
import re
from html.parser import HTMLParser
from typing import Any, Dict, List, Optional, Sequence, Tuple

from src.board.owner import owner_checks
from src.board.proof import proof_judge, proof_reports, proof_verdicts

logger = logging.getLogger(__name__)

NOT_JUDGED = "not judged"
NO_PROOF = "no proof"
AVAILABLE = "available"
UNKNOWN = "unknown"

#: Screenshots one read returns, and the base64 characters they may take together.
MAX_SHOTS = 8
MAX_SHOT_CHARS = 3_000_000
#: The owner's answer lines fleet-config and the Board write on an issue.
_BLOCK_MARKER = "<!-- owner-check v1 -->"
_ANSWER = re.compile(r"^-\s+answer:\s*(.+)$", re.MULTILINE)
_PROBLEM_LEAD = "**Owner validation found a problem**"
_STATE_WORDS = {
    proof_verdicts.OK: "ok",
    proof_verdicts.DOUBT: "doubt",
    proof_verdicts.DOUBT_UNRESOLVED: "doubt merged over",
    proof_verdicts.NOT_JUDGED: NOT_JUDGED,
}


class _TextParser(HTMLParser):
    """A report's words, one line per block; images, styles and scripts left out."""

    _BLOCKS = frozenset({"h1", "h2", "h3", "li", "p", "div", "figcaption", "section", "ul", "figure"})
    _SKIP = frozenset({"style", "script", "title"})

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.lines: List[str] = []
        self._words: List[str] = []
        self._skipping = 0

    def _flush(self) -> None:
        line = " ".join("".join(self._words).split())
        self._words = []
        # A report repeats its capture notes under every state: said once.
        if line and line not in self.lines:
            self.lines.append(line)

    def handle_starttag(self, tag: str, attrs: Any) -> None:
        if tag in self._SKIP:
            self._skipping += 1
        elif tag in self._BLOCKS:
            self._flush()

    def handle_endtag(self, tag: str) -> None:
        if tag in self._SKIP:
            self._skipping = max(0, self._skipping - 1)
        elif tag in self._BLOCKS:
            self._flush()

    def handle_data(self, data: str) -> None:
        if not self._skipping:
            self._words.append(data)

    def close(self) -> None:
        super().close()
        self._flush()


def report_text(page: str) -> str:
    parser = _TextParser()
    parser.feed(page)
    parser.close()
    return "\n".join(parser.lines)


def pick_shots(shots: Sequence[proof_judge.Shot]) -> Tuple[List[Dict[str, str]], str]:
    """The ``after`` screenshots that fit the caps, and a note saying what was left out."""
    after = [s for s in shots if s.phase == "after"]
    kept: List[Dict[str, str]] = []
    used = 0
    for shot in after:
        if len(kept) >= MAX_SHOTS or used + len(shot.data) > MAX_SHOT_CHARS:
            continue
        used += len(shot.data)
        label = f"{shot.section or 'captured state'} ({shot.leg or 'unlabelled'})"
        kept.append({"label": label, "png_base64": shot.data})
    notes = []
    if len(after) > len(kept):
        notes.append(f"{len(after) - len(kept)} of {len(after)} screenshots left out (the cap is "
                     f"{MAX_SHOTS} and {MAX_SHOT_CHARS // 1_000_000} MB).")
    before = sum(1 for s in shots if s.phase == "before")
    if before:
        notes.append(f"The {before} before screenshots are not sent.")
    return kept, " ".join(notes)


def _index(repo: str, projects_dir: str) -> Optional[Dict[str, Any]]:
    """The repo's proof index; empty when it has none, ``None`` when it cannot be read."""
    folder = proof_reports.store_dir(repo, projects_dir)
    if folder is None:
        return None
    path = folder / proof_reports.INDEX_NAME
    try:
        if not path.exists():
            return {} if folder.parent.is_dir() else None
        rows = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        logger.warning("⚠️ proof index unreadable: %s", exc)
        return None
    return rows if isinstance(rows, dict) else None


def resolve(repo: str, number: int, index: Optional[Dict[str, Any]],
            verdicts: Dict[str, Any]) -> Tuple[int, List[int]]:
    """``(pr, others)`` for a number that names a PR or the issue a PR closed:
    the newest PR, and the older ones the same issue also has."""
    if (index and str(number) in index) or proof_verdicts.key(repo, number) in verdicts:
        return number, []
    found = {int(pr) for pr, row in (index or {}).items()
             if pr.isdigit() and isinstance(row, dict) and row.get("issue") == number}
    prefix = f"{repo}#"
    found |= {int(k[len(prefix):]) for k, row in verdicts.items()
              if k.startswith(prefix) and k[len(prefix):].isdigit()
              and isinstance(row, dict) and row.get("issue") == number}
    if not found:
        return number, []
    ordered = sorted(found, reverse=True)
    return ordered[0], ordered[1:]


def _verdict(repo: str, pr: int, row: Optional[Dict[str, Any]], projects_dir: str) -> Dict[str, Any]:
    if not row or row.get("state") not in proof_verdicts.STATES:
        return {"state": NOT_JUDGED, "reason": "no verdict is on file", "doubts": [], "criteria": []}
    state = row["state"]
    if state == proof_verdicts.DOUBT and proof_reports.merged_over_doubt(repo, pr, projects_dir):
        state = proof_verdicts.DOUBT_UNRESOLVED
    out: Dict[str, Any] = {
        "state": _STATE_WORDS[state],
        "reason": row.get("reason"),
        "summary": row.get("summary"),
        "doubts": list(row.get("doubts") or []),
        "criteria_met": row.get("criteria_met"),
        "criteria_total": row.get("criteria_total"),
        "judged_at": row.get("judged_at"),
    }
    # A verdict stored before each criterion's result was kept has only the counts.
    if isinstance(row.get("criteria"), list):
        out["criteria"] = row["criteria"]
    else:
        out["criteria"] = [] if state == proof_verdicts.NOT_JUDGED else UNKNOWN
    return out


def comment_notes(comments: Sequence[Dict[str, Any]]) -> List[Dict[str, str]]:
    """The owner's own answers among an issue's comments: the answer an owner
    check was cleared with, and a reported problem's description."""
    notes = []
    for comment in comments:
        body = str(comment.get("body") or "")
        at = str(comment.get("created_at") or "")
        if _BLOCK_MARKER in body:
            notes.extend({"at": at, "note": answer.strip()} for answer in _ANSWER.findall(body))
        elif body.startswith(_PROBLEM_LEAD):
            notes.append({"at": at, "note": body.replace("**", "").strip()})
    return notes


def _verdict_notes(row: Optional[Dict[str, Any]]) -> List[Dict[str, str]]:
    notes = []
    if row and row.get("accepted_at"):
        notes.append({"at": str(row["accepted_at"]), "note": "Looks fine"})
    filed = (row or {}).get("filed")
    if isinstance(filed, dict):
        notes.append({"at": str(filed.get("at") or ""), "note": f"Filed a fix: {filed.get('ref') or 'an issue'}"})
    return notes


def _owner_check(repo: str, numbers: Sequence[Any]) -> Any:
    """The open owner check on the issue or PR; ``None`` for none, unknown before a list landed."""
    refs = {f"{repo}#{n}" for n in numbers if isinstance(n, int)}
    snap = owner_checks.snapshot()
    if not snap["available"]:
        return UNKNOWN
    return next((item for item in snap["items"] if item["ref"] in refs), None)


def _proof(repo: str, pr: int, index: Optional[Dict[str, Any]], projects_dir: str) -> Dict[str, Any]:
    if index is None:
        return {"state": UNKNOWN, "note": "This repo's proof folder cannot be read."}
    if str(pr) not in index:
        return {"state": NO_PROOF}
    path = proof_reports.report_path(repo, pr, projects_dir)
    if path is None:
        return {"state": UNKNOWN, "note": "The index names a proof report that cannot be opened."}
    try:
        page = path.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        logger.warning("⚠️ proof report %s#%s unreadable: %s", repo, pr, exc)
        return {"state": UNKNOWN, "note": "The proof report cannot be read."}
    report = proof_judge.parse_report(page)
    shots, note = pick_shots(report.shots)
    return {"state": AVAILABLE, "title": report.title, "text": report_text(page), "shots": shots, "note": note}


def build(repo: str, number: int, projects_dir: str) -> Dict[str, Any]:
    """Everything stored about ``repo#number``'s proof, but the issue's comments."""
    index = _index(repo, projects_dir)
    verdicts = proof_verdicts.read_all()
    pr, older = resolve(repo, number, index, verdicts)
    row = verdicts.get(proof_verdicts.key(repo, pr))
    row = row if isinstance(row, dict) else None
    issue = (row or {}).get("issue") or ((index or {}).get(str(pr)) or {}).get("issue")
    check = _owner_check(repo, (issue, pr, number))
    notes = _verdict_notes(row)
    if isinstance(check, dict) and check.get("mark"):
        notes.append({"at": str(check.get("mark_at") or ""), "note": f"Owner check marked {check['mark']}"})
    return {
        "repo": repo, "pr": pr, "issue": issue, "older_prs": older,
        "verdict": _verdict(repo, pr, row, projects_dir),
        "owner_notes": notes,
        "owner_check": check,
        "proof": _proof(repo, pr, index, projects_dir),
    }

"""The read tools over the fleet's own records: one issue, the open owner
checks, one proof with its verdict, the chief's plan as the Board groups it and
the open design-review findings.

Every answer is stored data: no model call, no chief turn, nothing written.
What could not be read is said as ``unknown``, never as an empty list.
"""

from __future__ import annotations

from typing import Any, Dict, List, Mapping, Optional, Tuple

from src.board.cards import backlog_buckets, plan_groups
from src.voice_connector.answers import VoiceToolError, clip, read
from src.voice_connector.board_load import (
    LOADING,
    READY,
    BoardRead,
    not_ready_message,
    read_board,
)
from src.voice_connector.launcher import Fetch
from src.voice_connector.tooling.waiting_items import UNKNOWN, capped, owner_check

CHIEF_PLAN = "/api/board/chief-plan"
DESIGN_REVIEW = "/api/board/design-review"

#: The newest comments an issue read carries, and each one's length.
_COMMENTS = 10
_COMMENT_CAP = 1500
_NOTE_CAP = 300


def repo_name(repo: Any) -> str:
    """A spoken repo name as GitHub writes it: "app launcher" is ``app-launcher``."""
    return "-".join(str(repo or "").strip().lower().split())


def _target(repo: Any, number: Any) -> Tuple[str, int]:
    name = repo_name(repo)
    try:
        wanted = int(str(number).strip().lstrip("#"))
    except ValueError:
        wanted = 0
    if not name or wanted <= 0:
        raise VoiceToolError("Say the repo and the number.")
    return name, wanted


def _cut(text: str, limit: int) -> str:
    return text if len(text) <= limit else (
        f"{text[:limit]}… (cut here: {limit} of {len(text)} characters; the rest is on GitHub)")


def read_issue(fetch: Fetch, repo: Any, number: Any) -> Dict[str, Any]:
    name, wanted = _target(repo, number)
    issue = read(fetch, f"/api/board/issues/{name}/{wanted}")
    comments = [{**c, "body": _cut(str(c.get("body") or ""), _COMMENT_CAP)}
                for c in (issue.get("comments") or [])[-_COMMENTS:]]
    left_out = int(issue.get("comment_count") or 0) - len(comments)
    answer = {
        "summary": f"{name}#{wanted}, {issue.get('state')}: {issue.get('title')}",
        **{k: issue.get(k) for k in ("repo", "number", "title", "state", "state_reason", "url",
                                     "labels", "parent", "stages")},
        "body": capped(issue.get("body")) or None,
        "comments": comments,
    }
    if left_out > 0:
        answer["comments_left_out"] = f"{left_out} older comments are not included."
    missing = int(issue.get("stage_count") or 0) - len(issue.get("stages") or [])
    if missing > 0:
        answer["stages_left_out"] = f"{missing} more stage issues are not included."
    return answer


def _touches(item: Mapping[str, Any], repo: str) -> bool:
    return str(item.get("repo") or "").lower() == repo or any(
        str(r).lower().startswith(f"{repo}#") for r in item.get("unblocks") or [])


def list_owner_checks(fetch: Fetch, repo: Optional[str] = None) -> Dict[str, Any]:
    """Every open owner check, set-aside ones included; ``repo`` keeps those
    on that repo's issues or unblocking them."""
    loaded = read_board(fetch, "owner_checks")
    section = loaded.board.get("owner_checks") or {}
    if loaded.state != READY:
        return _not_ready("owner_checks", loaded, "the owner checks")
    wanted = repo_name(repo)
    checks = []
    for item in section.get("items") or []:
        if wanted and not _touches(item, wanted):
            continue
        checks.append({"repo": item.get("repo"), "number": item.get("number"),
                       **owner_check(item), "set_aside": item.get("mark")})
    notes = []
    if section.get("error"):
        notes.append("The last refresh of the owner checks failed, so they may be out of date.")
    unread = [str(u.get("repo") or "?") for u in section.get("unknown") or []]
    if unread:
        notes.append(f"The owner checks of {clip(', '.join(unread), 160)} could not be read, so there may be more.")
    if not checks and not notes:
        notes.append(f"No owner check is open for {wanted}." if wanted else "No owner check is open.")
    answer: Dict[str, Any] = {"count": len(checks), "owner_checks": checks}
    if notes:
        answer["message"] = " ".join(notes)
    return answer


def _not_ready(key: str, loaded: BoardRead, what: str) -> Dict[str, Any]:
    """Loading says so and failed says why; neither is "unknown" or an empty list."""
    return {key: LOADING if loaded.state == LOADING else UNKNOWN,
            "message": not_ready_message(loaded, what)}


def read_proof(fetch: Fetch, repo: Any, number: Any) -> Tuple[Dict[str, Any], List[Dict[str, str]]]:
    """``(answer, screenshots)``: the screenshots travel as image content, so
    the answer only names them."""
    name, wanted = _target(repo, number)
    detail = read(fetch, f"/api/board/proof/{name}/{wanted}/detail")
    verdict = dict(detail.get("verdict") or {})
    proof = dict(detail.get("proof") or {})
    shots = proof.pop("shots", None) or []
    if "text" in proof:
        proof["text"] = capped(proof["text"])
    proof["screenshots"] = [shot["label"] for shot in shots]
    if verdict.get("criteria") == UNKNOWN:
        verdict["criteria_note"] = ("This verdict was stored before each criterion's result was kept: only "
                                    "the counts are known, and an unmet one is among the doubts.")
    notes = list(detail.get("owner_notes") or [])
    from_comments = detail.get("comment_notes")
    if isinstance(from_comments, list):
        notes += [{**n, "note": _cut(str(n.get("note") or ""), _NOTE_CAP)} for n in from_comments]
    check = detail.get("owner_check")
    doubts = len(verdict.get("doubts") or [])
    said = f"{doubts} doubt{'s' if doubts != 1 else ''}" if doubts else str(verdict.get("state"))
    answer: Dict[str, Any] = {
        "summary": f"{name} PR {detail.get('pr')}: {said}"
                   + (f"; {proof.get('state')}" if proof.get("state") != "available" else ""),
        "repo": name, "pr": detail.get("pr"), "issue": detail.get("issue"),
        "verdict": verdict,
        "owner_notes": notes,
        "owner_check": owner_check(check) if isinstance(check, dict) else check,
        "proof": proof,
    }
    if from_comments == UNKNOWN:
        answer["message"] = "The issue's comments could not be read, so there may be more owner notes."
    if detail.get("older_prs"):
        answer["older_prs"] = detail["older_prs"]
    return answer, shots


def _plan_row(row: Mapping[str, Any]) -> Dict[str, Any]:
    key = backlog_buckets.issue_key(row.get("ref"), row.get("repo"))
    held = plan_groups.is_held(row)
    out: Dict[str, Any] = {
        "repo": row.get("repo") or (key[0] if key else None),
        "number": key[1] if key else None,
        "title": row.get("title") or None,
        "status": row.get("status") or None,
    }
    if row.get("note"):
        out["note"] = clip(row["note"], _NOTE_CAP)
    if row.get("closed_at"):
        out["closed_at"] = row["closed_at"]
    if held:
        out["reason"] = row.get("reason") or None
        out["clears"] = row.get("clears") or None
        if row.get("live"):
            out["live"] = row["live"]
    return out


def _group(name: str, heading: str, rows: List[Mapping[str, Any]]) -> Dict[str, Any]:
    return {"group": name, "heading": heading, "count": len(rows), "rows": [_plan_row(r) for r in rows]}


def read_plan_groups(fetch: Fetch, repo: Optional[str] = None) -> Dict[str, Any]:
    plan = read(fetch, CHIEF_PLAN)
    state = plan.get("state")
    if state == "empty":
        return {"groups": [], "message": "The chief's plan is empty."}
    if state != "ok":
        return {"groups": UNKNOWN, "message": "The chief's plan cannot be read right now."}
    loaded = read_board(fetch, "github")
    board = loaded.board
    wanted = repo_name(repo) or None
    rows = [r for r in plan.get("queue") or [] if plan_groups.row_shown(r, wanted)]
    finished = [r for r in plan.get("history") or [] if plan_groups.row_shown(r, wanted)]
    index = plan_groups.bucket_index((board.get("columns") or {}).get("backlog") or [])
    lanes = [{k: lane.get(k) or None for k in ("repo", "item", "status", "model")}
             for lane in plan.get("lanes") or [] if plan_groups.row_shown(
                 {"repo": lane.get("repo"), "ref": lane.get("item")}, wanted)]
    answer: Dict[str, Any] = {"updated_at": plan.get("updated_at") or None, "lanes": lanes}
    github = board.get("github") or {}
    if index is None:
        # The card's own fallback: the two groups the plan's status can tell apart.
        answer["groups"] = [
            _group("queue", "Queue", [r for r in rows if not plan_groups.is_held(r)]),
            _group("parked", "Parked", [r for r in rows if plan_groups.is_held(r)]),
        ]
        if finished:
            answer["groups"].append(_group(plan_groups.CLOSED, "Closed", finished))
        answer["not_computed"] = [heading for name, heading in plan_groups.CARD_GROUPS
                                  if name not in (backlog_buckets.QUEUED, plan_groups.OTHER, plan_groups.CLOSED)]
        answer["message"] = (
            f"{not_ready_message(loaded, 'the Backlog')} Until then these groups are unknown, not empty: "
            "rows are split by the plan's own status only." if loaded.state != READY else
            "The Backlog has no buckets yet, so these groups are unknown, not empty: rows are "
            "split by the plan's own status only.")
        return answer
    groups = plan_groups.group_rows(rows, index)
    groups[plan_groups.CLOSED] = finished
    answer["groups"] = [_group(name, heading, groups[name]) for name, heading in plan_groups.CARD_GROUPS]
    notes = []
    if github.get("error"):
        notes.append("The last GitHub refresh failed, so the groups may be out of date.")
    if github.get("truncated"):
        notes.append("GitHub cut the open issue list, so some rows may show as not loaded.")
    if notes:
        answer["message"] = " ".join(notes)
    return answer


def list_design_findings(fetch: Fetch, repo: Optional[str] = None) -> Dict[str, Any]:
    body = read(fetch, DESIGN_REVIEW)
    if not body.get("available"):
        return {"repos": UNKNOWN, "message": "The design-review issues could not be read, so their findings "
                                             "are unknown."}
    wanted = repo_name(repo)
    repos = [r for r in body.get("repos") or [] if not wanted or str(r.get("repo") or "").lower() == wanted]
    answer: Dict[str, Any] = {"repos": repos}
    notes = []
    unread = [str(r.get("repo")) for r in repos if r.get("findings") == UNKNOWN]
    if unread:
        notes.append(f"The findings of {', '.join(unread)} are unknown: the issue has no readable Findings list.")
    if body.get("truncated"):
        notes.append("There are more design-review issues than one read returns.")
    if not repos:
        notes.append(f"No open design-review issue for {wanted}." if wanted else "No open design-review issue.")
    if notes:
        answer["message"] = " ".join(notes)
    return answer

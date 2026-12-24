"""Issue lookups over ``gh``, beside :mod:`src.clients.github`, which files them."""

from __future__ import annotations

import json
from typing import Any, Dict, List, Optional, Tuple

from src.clients import github


def open_issue_titled(owner: str, repo: str, title: str) -> Optional[str]:
    """The URL of an open issue on ``owner/repo`` with exactly ``title``, else None.

    :class:`~src.clients.github.GhError` when the list did not read, so a caller never files blind.
    """
    out = github._run_gh(["issue", "list", "--repo", f"{owner}/{repo}", "--state", "open",
                          "--limit", "500", "--json", "title,url"])
    try:
        return next((str(r["url"]) for r in json.loads(out) if r["title"] == title), None)
    except (ValueError, KeyError, TypeError) as exc:
        raise github.GhError(f"gh issue list printed no issues: {exc}") from exc


_ISSUE_DETAIL_QUERY = """
query($owner:String!,$repo:String!,$number:Int!){repository(owner:$owner,name:$repo){issue(number:$number){
  number title body state stateReason url
  labels(first:30){nodes{name}}
  comments(last:30){totalCount nodes{author{login} createdAt body}}
  parent{number title state repository{name}}
  subIssues(first:50){totalCount nodes{number title state repository{name} labels(first:15){nodes{name}}}}
}}}
"""

_LABELLED_QUERY = """
query($q:String!){search(query:$q,type:ISSUE,first:50){issueCount nodes{... on Issue{
  number title url body repository{name} comments(last:1){nodes{createdAt body}}
}}}}
"""


def _graphql(query: str, **variables: Any) -> Dict[str, Any]:
    args = ["api", "graphql", "-f", f"query={query}"]
    for name, value in variables.items():
        args += ["-F" if isinstance(value, int) else "-f", f"{name}={value}"]
    try:
        data = json.loads(github._run_gh(args) or "{}").get("data")
    except (ValueError, AttributeError) as exc:
        raise github.GhError(f"gh api graphql: unparseable reply: {exc}") from exc
    if not isinstance(data, dict):
        raise github.GhError("gh api graphql: the reply carried no data")
    return data


def _linked(node: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    if not node:
        return None
    row = {"repo": (node.get("repository") or {}).get("name"), "number": node.get("number"),
           "title": node.get("title"), "state": str(node.get("state") or "").lower()}
    if "labels" in node:
        row["labels"] = [label["name"] for label in node["labels"]["nodes"]]
    return row


def issue_detail(owner: str, repo: str, number: int) -> Optional[Dict[str, Any]]:
    """One issue's text, labels, last 30 comments and linked issues; ``None``
    when the number is not an issue. :class:`github.GhError` when unread."""
    node = (_graphql(_ISSUE_DETAIL_QUERY, owner=owner, repo=repo, number=number)
            .get("repository") or {}).get("issue")
    if not node:
        return None
    comments = node.get("comments") or {}
    stages = node.get("subIssues") or {}
    return {
        "repo": repo, "number": node["number"], "title": node.get("title"), "body": node.get("body") or "",
        "state": str(node.get("state") or "").lower(),
        "state_reason": str(node.get("stateReason") or "").lower() or None,
        "url": node.get("url"),
        "labels": [label["name"] for label in (node.get("labels") or {}).get("nodes") or []],
        "comments": [
            {"author": (c.get("author") or {}).get("login"), "created_at": c.get("createdAt"),
             "body": c.get("body") or ""}
            for c in comments.get("nodes") or []
        ],
        "comment_count": comments.get("totalCount", 0),
        "parent": _linked(node.get("parent")),
        "stages": [_linked(n) for n in stages.get("nodes") or []],
        "stage_count": stages.get("totalCount", 0),
    }


def open_issues_labelled(owner: str, label: str) -> Tuple[List[Dict[str, Any]], bool]:
    """``(issues, truncated)``: every open issue of ``owner``'s carrying
    ``label``, each with its body and latest comment."""
    query = f"user:{owner} is:issue is:open label:{label}"
    search = _graphql(_LABELLED_QUERY, q=query).get("search") or {}
    issues = []
    for node in search.get("nodes") or []:
        if not node:
            continue
        last = ((node.get("comments") or {}).get("nodes") or [None])[-1] or {}
        issues.append({
            "repo": (node.get("repository") or {}).get("name"), "number": node.get("number"),
            "url": node.get("url"), "body": node.get("body") or "",
            "note": last.get("body"), "noted_at": last.get("createdAt"),
        })
    return issues, search.get("issueCount", 0) > len(issues)

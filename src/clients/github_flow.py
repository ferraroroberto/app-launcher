"""Each issue and merged PR of one repo, for the Coding page's work-flow store.

One GraphQL document per page: issues with their close reason and the merged PR
that closed them, and the merged PRs themselves. Both come most-recently-updated
first and stop at ``since``, so a refresh costs about a point per repo.
"""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any, Dict, List, Optional

from src.clients import github

PAGE = 100
MAX_PAGES = 400

_ISSUES = (
    "$isince: DateTime, $iafter: String",
    f"i: issues(first: {PAGE}, orderBy: {{field: UPDATED_AT, direction: DESC}}, "
    "filterBy: {since: $isince}, after: $iafter) { pageInfo { hasNextPage endCursor } nodes { "
    "number title url createdAt closedAt stateReason "
    "closedByPullRequestsReferences(first: 5, includeClosedPrs: false) { nodes { number mergedAt } } } }",
)
_MERGES = (
    "$pafter: String",
    f"p: pullRequests(first: {PAGE}, states: MERGED, "
    "orderBy: {field: UPDATED_AT, direction: DESC}, after: $pafter) { "
    "pageInfo { hasNextPage endCursor } nodes { number mergedAt updatedAt } }",
)
_BLOCKS = {"i": _ISSUES, "p": _MERGES}


def _query(active: List[str]) -> str:
    declared = ", ".join(["$owner: String!", "$name: String!", *(_BLOCKS[key][0] for key in active)])
    blocks = " ".join(_BLOCKS[key][1] for key in active)
    return (
        f"query({declared}) {{ rateLimit {{ remaining }} "
        f"repository(owner: $owner, name: $name) {{ {blocks} }} }}"
    )


def _issue(node: Dict[str, Any]) -> Dict[str, Any]:
    """One issue; ``pr`` is the last merged PR that closed it, None when GitHub names none."""
    closers = ((node.get("closedByPullRequestsReferences") or {}).get("nodes")) or []
    merged = sorted((pr for pr in closers if pr and pr.get("mergedAt")), key=lambda pr: pr["mergedAt"])
    return {
        "number": int(node["number"]),
        "title": str(node.get("title") or ""),
        "url": str(node.get("url") or ""),
        "created_at": node["createdAt"],
        "closed_at": node.get("closedAt"),
        "reason": node.get("stateReason"),
        "pr": int(merged[-1]["number"]) if merged else None,
        "merged_at": merged[-1]["mergedAt"] if merged else None,
    }


def _fetch(owner: str, name: str, active: List[str], cursors: Dict[str, Optional[str]],
           since: Optional[str]) -> Dict[str, Any]:
    args = ["api", "graphql", "-f", f"query={_query(active)}", "-f", f"owner={owner}", "-f", f"name={name}"]
    if since and "i" in active:
        args += ["-f", f"isince={since}"]
    for key in active:
        if cursors[key]:
            args += ["-f", f"{key}after={cursors[key]}"]
    try:
        body = json.loads(github._run_gh(args) or "{}")
    except ValueError as exc:
        raise github.GhError(f"gh returned unparseable JSON: {exc}") from exc
    data = (body.get("data") if isinstance(body, dict) else None) or {}
    if not isinstance(data.get("repository"), dict):
        raise github.GhError(f"{owner}/{name} is not readable with this token")
    return data


def repo_flow(owner: str, name: str, since: Optional[datetime] = None) -> Dict[str, Any]:
    """``{"issues", "merges", "remaining"}`` changed since ``since`` (None reads everything).

    :class:`~src.clients.github.GhError` on any failure; a partial read is never returned.
    """
    if not (github._SAFE_NAME.match(owner) and github._SAFE_NAME.match(name)):
        raise github.GhError(f"unsafe repository name {owner}/{name}")
    since_text = github._gh_stamp(since) if since else None
    result: Dict[str, Any] = {"issues": [], "merges": [], "remaining": None}
    cursors: Dict[str, Optional[str]] = {"i": None, "p": None}
    active = ["i", "p"]
    for _ in range(MAX_PAGES):
        data = _fetch(owner, name, active, cursors, since_text)
        points = (data.get("rateLimit") or {}).get("remaining")
        result["remaining"] = points if isinstance(points, int) else result["remaining"]
        repo = data["repository"]
        if "i" in active:
            nodes, cursors["i"] = github._connection_page(repo.get("i"))
            result["issues"] += [_issue(node) for node in nodes]
        if "p" in active:
            nodes, cursors["p"] = github._connection_page(repo.get("p"))
            result["merges"] += [
                {"number": int(node["number"]), "merged_at": node["mergedAt"]} for node in nodes if node.get("mergedAt")
            ]
            if since_text and nodes and str(nodes[-1].get("updatedAt") or "") < since_text:
                cursors["p"] = None
        active = [key for key in active if cursors[key]]
        if not active:
            return result
    raise github.GhError(f"{owner}/{name}: more than {MAX_PAGES} pages")

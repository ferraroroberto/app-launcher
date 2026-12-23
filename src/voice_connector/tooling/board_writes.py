"""The Board's write tools: ``dispatch_issue`` and ``file_issue``.

``dispatch_issue`` does what the Board's dispatch bar does
(``POST /api/board/issues/start``): it starts ``/issue-<mode> <N>`` in a new
session. The chief's own dispatch rules (repo occupancy, the lane cap) live in
fleet-config and do not apply here; to use them, the owner tells the chief.
"""

from __future__ import annotations

import re
from typing import Any, Dict

from src.voice_connector.answers import VoiceToolError, clip, refused, short_id, write
from src.voice_connector.guard.guards import refusal
from src.voice_connector.launcher import LauncherError, Post

START = "/api/board/issues/start"
FILE = "/api/board/issues/file"
MODES = ("start", "yolo")

_ISSUE_NUMBER = re.compile(r"/issues/(\d+)\b")


def dispatch_args(repo: str, number: Any, mode: str) -> Dict[str, Any]:
    """The checked arguments of one dispatch; a spoken error when they are not."""
    name = " ".join(str(repo or "").split())
    if not name:
        raise VoiceToolError("Say which repository.")
    try:
        issue = int(str(number).strip().lstrip("#"))
    except (TypeError, ValueError) as exc:
        raise VoiceToolError("Say the issue number.") from exc
    if issue <= 0:
        raise VoiceToolError("Say the issue number.")
    chosen = " ".join(str(mode or "start").split()).lower()
    if chosen not in MODES:
        raise VoiceToolError("The mode is start or yolo.")
    return {"repo": name, "number": issue, "mode": chosen}


def dispatch_summary(args: Dict[str, Any]) -> str:
    return (f"Start issue {args['number']} in {args['repo']} in yolo mode: it plans, builds and "
            "ships with no stop for approval.")


def dispatch_issue(post: Post, repo: str, number: int, mode: str) -> Dict[str, Any]:
    try:
        _status, body = write(post, START, {"repo": repo, "number": number, "mode": mode})
    except LauncherError as exc:
        raise refused(exc) from exc
    sid = short_id((body.get("session") or {}).get("session_id") or body.get("session_id"))
    return {
        "repo": repo,
        "number": number,
        "session": sid,
        "message": f"Started issue {number} in {repo} with {mode}." + (f" Its short id is {sid}." if sid else ""),
    }


def file_issue(post: Post, repo: str, title: str, body: str) -> Dict[str, Any]:
    name = " ".join(str(repo or "").split())
    heading = " ".join(str(title or "").split())
    text = str(body or "").strip()
    if not name:
        raise VoiceToolError("Say which repository.")
    if not heading:
        raise VoiceToolError("Say the issue's title.")
    refused_text = refusal(f"{heading}\n{text}", steer=False)
    if refused_text is not None:
        raise refused_text
    try:
        _status, answer = write(post, FILE, {"repo": name, "title": heading, "body": text})
    except LauncherError as exc:
        raise refused(exc) from exc
    found = _ISSUE_NUMBER.search(str(answer.get("url") or ""))
    number = found.group(1) if found else ""
    repo_name = str(answer.get("repo") or name)
    return {
        "repo": repo_name,
        "number": int(number) if number else None,
        "message": (f"Filed issue {number} on {repo_name}: {clip(heading, 80)}." if number
                    else f"Filed the issue on {repo_name}."),
    }

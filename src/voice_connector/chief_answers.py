"""``answer_chief``: answer one of the chief's questions or one owner check,
as the Board's answer sheet does.

The request is the sheet's own (``app/webapp/static/board/board-answers.js``
``answersBody`` and ``composeAnswers``, ``owner-checks.js``
``ownerMessageLine``) to ``POST /api/board/answers``, so the chief reads a
voice answer exactly as it reads a tapped one. The sheet's rules come with it:
a message for the chief goes only while the chief runs, and an owner check
the chief must act on (a problem, a pause, a close) waits for it.

Like the session prompts it runs in two halves: :func:`chief_hold` reads the
item and builds the answer, sending nothing; :func:`chief_send` runs from
``confirm_action``, reads the item again and posts.
"""

from __future__ import annotations

import enum
import re
import uuid
from typing import Any, Dict, List

from src.board import backlog_buckets, owner_checks
from src.voice_connector.answers import (
    VoiceToolError,
    choose,
    clip,
    options_list,
    pick,
    read,
    refused,
    write,
)
from src.voice_connector.guards import refusal
from src.voice_connector.launcher import Fetch, LauncherError, Post
from src.voice_connector.sessions import (
    BOARD,
    CHIEF,
    CHIEF_PLAN,
    open_chief_questions,
    question_key,
    waiting_owner_checks,
)

ANSWERS = "/api/board/answers"

#: Each owner-check kind's options, ``(answer, label)``, as the sheet lists them.
OWNER_OPTIONS = {
    owner_checks.VALIDATE_AFTER: (("validated", "Validated"), ("problem", "Problem found")),
    owner_checks.BEFORE_START: (("done", "Done"), ("pending", "Pending"), ("pause", "Pause"),
                                ("close", "Close (won't do)")),
}
#: An answer the chief has to act on, so it must be running (owner-checks.js ownerNeedsChief).
_NEEDS_CHIEF = ("problem", "pause", "close")
_GROUP_LABELS = {backlog_buckets.BEFORE_START_GROUP: "Before start",
                 backlog_buckets.VALIDATE_TO_CLOSE: "Validate to close", backlog_buckets.TRY_SHIPPED: "Try shipped"}
_ANSWER_SEP = " \u2192 "
_REF = re.compile(r"^([A-Za-z0-9_.-]+)\s*(?:#|number |issue )?\s*(\d+)$")

CHIEF_NOT_RUNNING = ("The chief is not running, so it cannot be told. Nothing was sent; start the chief "
                     "first.")
CHIEF_UNKNOWN = ("The launcher cannot tell whether the chief is running, so nothing was sent. Try again "
                 "in a moment.")


def _one_line(text: Any) -> str:
    return " ".join(str(text or "").split())


def _ref_words(ref: Any) -> str:
    found = _REF.match(_one_line(ref).lower())
    return f"{found.group(1)}#{found.group(2)}" if found else ""


class ChiefRun(enum.Enum):
    """Whether the chief runs, as the Board reads it (chief-plan.js chiefRunState)."""

    RUNNING = "running"
    STOPPED = "stopped"
    UNKNOWN = "unknown"


def chief_state(board: Dict[str, Any]) -> ChiefRun:
    """The chief's run state from the Board's columns; unknown when the
    launcher could not reach its session host."""
    for cards in (board.get("columns") or {}).values():
        for card in cards or []:
            if not isinstance(card, dict):
                continue
            chief = card.get("label") == CHIEF or (card.get("kind") == "pty" and card.get("name") == CHIEF)
            if chief and card.get("alive") is not False:
                return ChiefRun.RUNNING
    reachable = (board.get("live_sessions") or {}).get("available") is not False
    return ChiefRun.STOPPED if reachable else ChiefRun.UNKNOWN


def _find(plan: Dict[str, Any], board: Dict[str, Any], item: Any) -> Dict[str, Any]:
    """The owner check ``item`` names by its ref, or the open chief question
    it names by its number in the spoken list, its id or its words."""
    ref = _ref_words(item)
    if ref:
        owner = [it for it in waiting_owner_checks(board) if _ref_words(it["ref"]) == ref]
        if owner:
            return {"owner": owner[0]}
    questions = open_chief_questions(plan)
    if not questions:
        if ref:
            raise VoiceToolError(f"No owner check waits on {ref}, and the chief has no open question. "
                                 "Nothing was sent.")
        raise VoiceToolError("The chief has no open question. Nothing was sent.")
    wanted = _one_line(item).lower()
    by_id = [q for q in questions if str(q[1].get("id") or "").lower() == wanted]
    index, question = by_id[0] if len(by_id) == 1 else pick(
        questions, item, lambda q: q[1].get("question") or q[1].get("text"), "chief question")
    return {"question": question, "index": index}


def _plan_version(plan: Dict[str, Any]) -> str:
    return str(plan.get("updated_at") or "") if plan.get("state") == "ok" else ""


# ------------------------------------------------------------ the chief's question


def _question_answer(question: Dict[str, Any], choice: Any, text: str) -> str:
    """The answer as the sheet writes it: the picked label (marked when it is
    the recommended one), then ``Other:`` and the owner's words."""
    options = [o for o in question.get("options") or [] if isinstance(o, dict)]
    parts = []
    if str(choice or "").strip():
        if not options:
            raise VoiceToolError("That question has no options; say the answer in your own words. "
                                 "Nothing was sent.")
        opt = options[choose([str(o.get("label") or "") for o in options], choice)]
        parts.append(str(opt.get("label") or "") + (" (recommended)" if opt.get("recommended") else ""))
    if text:
        parts.append("Other: " + text)
    if not parts:
        labels = options_list([str(o.get("label") or "") for o in options])
        raise VoiceToolError("Say which option, or the answer in your own words."
                             + (f" The options are: {labels}." if labels else ""))
    return "; ".join(parts)


def question_head(index: int, question: Dict[str, Any], answer: str) -> str:
    """The sheet's ``head`` for one answered question, the only one shown."""
    tag = question.get("ref") or question.get("repo")
    line = (f"{index + 1}. " + (f"[{tag}] " if tag else "")
            + _one_line(question.get("question") or question.get("text")) + _ANSWER_SEP + answer
            + (f" {{id: {question['id']}}}" if question.get("id") else ""))
    return "Answers from the Board (1 of 1):\n" + line


# ---------------------------------------------------------------- owner check


def owner_group(item: Dict[str, Any]) -> str:
    """An owner check's group: the Board's stamp, else the Board's own rule."""
    return str(item.get("group") or "") or backlog_buckets.owner_group(item)


def owner_line(item: Dict[str, Any], ans: Dict[str, Any]) -> str:
    """The chief's line for one applied answer (owner-checks.js ownerMessageLine, no files)."""
    what = f" {item['title']}" if item.get("title") else ""
    note = f" (note: {ans['text']})" if ans.get("text") else ""
    head = f"[{item['ref']}] "
    if ans["answer"] == "validated":
        return f"{head}Validated:{what}{note}"
    if ans["answer"] == "done":
        return f"{head}Before-start step done:{what}{note}"
    if ans["answer"] == "problem":
        return f"{head}Problem found validating{what}: {ans['text']} (please file a fix)"
    return f"{head}Before-start: {ans['answer']}" + (f" - {item['title']}" if item.get("title") else "") + note


def _owner_answer(item: Dict[str, Any], choice: Any, text: str) -> Dict[str, Any]:
    options = OWNER_OPTIONS.get(str(item.get("kind") or ""))
    if not options:
        raise VoiceToolError("That owner check can only be answered on the Board. Nothing was sent.")
    answer = options[choose([label for _a, label in options], choice)][0]
    if answer == "problem" and not text:
        raise VoiceToolError("Say what the problem is, so the chief can file a fix. Nothing was sent.")
    ans = {"ref": item["ref"], "kind": item["kind"], "answer": answer}
    if text:
        ans["text"] = text
    return ans


# ------------------------------------------------------------------ the tool


def _chief_body(plan: Dict[str, Any], head: str, heading: str, lines: List[Dict[str, str]],
                ids: List[str]) -> Dict[str, Any]:
    return {"key": str(uuid.uuid4()), "head": head, "owner_heading": heading, "owner_lines": lines,
            "also": "", "plan_updated_at": _plan_version(plan), "answered_ids": ids}


def answers_body(held: Dict[str, Any], plan: Dict[str, Any], tell: bool) -> Dict[str, Any]:
    """The sheet's request for the held answer; ``tell`` is whether the chief
    runs, so a message can go to it."""
    if held["kind"] == "question":
        return {"owner": [], "chief": _chief_body(plan, held["head"], "Owner checks answered on the Board:",
                                                 [], [held["key"]])}
    key = str(uuid.uuid4())
    owner = [{"key": key, **held["answer"]}]
    if not tell:
        return {"owner": owner, "chief": None}
    heading = "Owner checks answered on the Board: " + _GROUP_LABELS.get(held["group"], held["group"])
    return {"owner": owner, "chief": _chief_body(plan, "", heading, [{"key": key, "line": held["line"]}], [])}


def _needs_running(run: ChiefRun) -> None:
    if run is not ChiefRun.RUNNING:
        raise VoiceToolError(CHIEF_UNKNOWN if run is ChiefRun.UNKNOWN else CHIEF_NOT_RUNNING)


def chief_hold(fetch: Fetch, item: Any, choice: Any, text: Any) -> Dict[str, Any]:
    words = _one_line(text)
    if words:
        refused_text = refusal(words)
        if refused_text is not None:
            raise refused_text
    if not _one_line(item):
        raise VoiceToolError("Say which item: a chief question's number in the list, or an owner check's "
                             "repo and issue number.")
    board = read(fetch, BOARD)
    plan = read(fetch, CHIEF_PLAN)
    found = _find(plan, board, item)
    run = chief_state(board)
    if "question" in found:
        question, index = found["question"], found["index"]
        _needs_running(run)
        answer = _question_answer(question, choice, words)
        args = {"kind": "question", "key": question_key(question, index), "version": _plan_version(plan),
                "head": question_head(index, question, answer)}
        summary = (f"Answer the chief's question {clip(question.get('question') or question.get('text'), 200)} "
                   f"with: {clip(answer, 200)}.")
        return {"arguments": args, "summary": summary, "session": CHIEF}
    owner = found["owner"]
    ans = _owner_answer(owner, choice, words)
    if ans["answer"] in _NEEDS_CHIEF:
        _needs_running(run)
    label = dict(OWNER_OPTIONS[owner["kind"]])[ans["answer"]]
    args = {"kind": "owner", "ref": owner["ref"], "answer": ans, "group": owner_group(owner),
            "line": owner_line(owner, ans)}
    summary = (f"Answer the owner check {owner['ref']}, {clip(owner.get('title'), 120)}, with {label}"
               + (f", note: {clip(words, 200)}" if words else "") + ".")
    return {"arguments": args, "summary": summary, "session": ""}


def _still_open(held: Dict[str, Any], plan: Dict[str, Any], board: Dict[str, Any]) -> None:
    """Refuse when the held item was answered, or changed, since the read-back."""
    if held["kind"] == "question":
        keys = {question_key(q, i) for i, q in open_chief_questions(plan)}
        if held["key"] in set(plan.get("answered") or []):
            raise VoiceToolError("That chief question was already answered, so nothing was sent.")
        if _plan_version(plan) != held["version"] or held["key"] not in keys:
            raise VoiceToolError("The chief's questions changed since this one was read out, so nothing was "
                                 "sent. Ask what is waiting again.")
        return
    if not any(it["ref"] == held["ref"] for it in waiting_owner_checks(board)):
        raise VoiceToolError(f"The owner check {held['ref']} was already answered, so nothing was sent.")


def chief_send(fetch: Fetch, post: Post, held: Dict[str, Any]) -> Dict[str, Any]:
    board = read(fetch, BOARD)
    plan = read(fetch, CHIEF_PLAN)
    _still_open(held, plan, board)
    run = chief_state(board)
    if held["kind"] == "question" or held["answer"]["answer"] in _NEEDS_CHIEF:
        _needs_running(run)
    body = answers_body(held, plan, run is ChiefRun.RUNNING)
    try:
        write(post, ANSWERS, body)
    except LauncherError as exc:
        raise refused(exc) from exc
    what = "the chief's question" if held["kind"] == "question" else f"the owner check {held['ref']}"
    return {"session": CHIEF if held["kind"] == "question" else "", "verdict": "sent",
            "message": f"Sent the answer to {what} through the Board, as a tapped answer goes."}


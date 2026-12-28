"""The items that wait on the owner, in full: the fields the Board's answer
sheet shows for a chief question (``app/webapp/static/board/board-answers.js``
``renderItem``) and for an owner check (``owner-checks.js`` ``ownerSheetBlock``),
plus a question a session asks, as plain values a voice model can read out.

Three values are kept apart in every field: the text itself, ``None`` when
whoever wrote the item left the field out, and :data:`UNKNOWN` when the
launcher could not read it. Each item leads with ``summary``, one short line to
speak; long text is cut with a note that says so, never silently.
"""

from __future__ import annotations

from typing import Any, Dict, Iterable, List, Optional

from src.board.cards import backlog_buckets
from src.board.owner import owner_checks
from src.voice_connector.answers import clip

#: A field, or a whole list, the launcher could not read.
UNKNOWN = "unknown"
#: The longest one text field runs; as much as one ``read_output`` answer.
TEXT_CAP = 4000

#: Each owner-check kind's options, ``(answer, label, description)``, as the
#: sheet lists them (owner-checks.js ``OPTIONS``).
OWNER_OPTIONS = {
    owner_checks.VALIDATE_AFTER: (
        ("validated", "Validated", "It works: removes the label and notes it on the issue"),
        ("problem", "Problem found", "Describe it in Other: the chief files a fix"),
    ),
    owner_checks.BEFORE_START: (
        ("done", "Done", "The step is done: removes the label so the work can start"),
        ("pending", "Pending", "Not yet: asks again tomorrow"),
        ("pause", "Pause", "Hold the work: the chief pauses it"),
        ("close", "Close (won't do)", "Drop it: the chief closes the issue"),
    ),
}
GROUP_LABELS = {
    backlog_buckets.BEFORE_START_GROUP: "Before start",
    backlog_buckets.VALIDATE_TO_CLOSE: "Validate to close",
    backlog_buckets.TRY_SHIPPED: "Try shipped",
}
# Where a step runs, and why an item has no note (owner-step.js).
_WHERE = {"terminal": "Terminal", "elevated": "Elevated shell", "browser": "Browser on the PC",
          "phone": "Phone", "screen": "Screen"}
_NO_NOTE = {
    "missing": "No owner-check note on this issue, so no command is recorded.",
    "unrepairable": "No note could be written: nothing on the issue names a step, so no command is recorded.",
    UNKNOWN: ("Writing the missing note was not confirmed, so the command is unknown. "
              "The next refresh tries again."),
}

#: The question tools whose calls the answer route takes (Claude, Antigravity, Copilot).
QUESTION_TOOLS = ("AskUserQuestion", "ask_question", "ask_user")


def capped(text: Any) -> str:
    """``text``, cut at a word past :data:`TEXT_CAP` with a note that it was."""
    whole = str(text or "").strip()
    if len(whole) <= TEXT_CAP:
        return whole
    kept = whole[:TEXT_CAP].rsplit(None, 1)[0]
    return f"{kept}… (cut here: {len(kept)} of {len(whole)} characters; the rest is on screen)"


def text_field(item: Dict[str, Any], name: str, unreadable: Iterable[str] = ()) -> Optional[str]:
    """One text field: its words, ``None`` when it was left out, or
    :data:`UNKNOWN` when the launcher did not send it or could not read it."""
    text = capped(item.get(name))
    if text:
        return text
    return UNKNOWN if name not in item or name in unreadable else None


def _options(options: List[Any]) -> List[Dict[str, Any]]:
    """A question's choices: label, description and, where the asker marks
    one, whether it is the recommended choice."""
    out = []
    for option in options:
        if not isinstance(option, dict):
            continue
        entry: Dict[str, Any] = {
            "label": capped(option.get("label")),
            "description": text_field(option, "description", option.get("unreadable") or ()),
        }
        if "recommended" in option:
            entry["recommended"] = option["recommended"] is True
        out.append(entry)
    return out


# ------------------------------------------------------------ the chief's question


def chief_question(item: Dict[str, Any], number: int) -> Dict[str, Any]:
    """One of the chief's open questions; ``number`` is its place in the list
    read out, which ``answer_chief`` takes back."""
    unreadable = item.get("unreadable") or ()
    question = capped(item.get("question") or item.get("text")) or UNKNOWN
    options: Any = UNKNOWN
    recommended: Any = UNKNOWN
    if isinstance(item.get("options"), list) and "options" not in unreadable:
        options = _options(item["options"])
        recommended = [o["label"] for o in options if o.get("recommended")]
    several = item.get("multi")
    ref = text_field(item, "ref", unreadable)
    return {
        "number": number,
        "summary": (f"{ref}: " if ref not in (None, UNKNOWN) else "") + clip(question, 200),
        "id": text_field(item, "id", unreadable),
        "ref": ref,
        "url": text_field(item, "ref_url", unreadable),
        "repo": text_field(item, "repo", unreadable),
        "asked_at": text_field(item, "asked_at", unreadable),
        "question": question,
        "detail": text_field(item, "detail", unreadable),
        "recommend": text_field(item, "recommendation", unreadable),
        "options": options,
        "recommended": recommended,
        "several_may_apply": several if isinstance(several, bool) and "multi" not in unreadable else UNKNOWN,
    }


# ---------------------------------------------------------------- the owner check


def owner_group(item: Dict[str, Any]) -> str:
    """An owner check's group: the Board's stamp, else the Board's own rule."""
    return str(item.get("group") or "") or backlog_buckets.owner_group(item)


def _try_field(item: Dict[str, Any], unreadable: Iterable[str]) -> Optional[str]:
    """What to try: the recorded words, else the lines the issue's own
    checklist offers, said to be from there (owner-checks.js ``tryNodes``)."""
    lines = [str(line) for line in item.get("try_lines") or []]
    if item.get("try") or not lines:
        return text_field(item, "try", unreadable)
    return capped(f"From the issue's {str(item.get('try_from') or 'checklist').lower()}: " + "; ".join(lines))


def _run_field(item: Dict[str, Any], unreadable: Iterable[str]) -> Any:
    """The exact steps, each with where it runs."""
    run = item.get("run")
    if not isinstance(run, list) or "run" in unreadable:
        return UNKNOWN
    steps = [{"where": _WHERE.get(str(line.get("where")), "Run"), "text": capped(line.get("text"))}
             for line in run if isinstance(line, dict)]
    return steps or None


def owner_check(item: Dict[str, Any]) -> Dict[str, Any]:
    """One owner check as its answer sheet shows it."""
    # A note whose writing was not confirmed leaves its fields unknown, and a
    # Try still to be quoted from the issue's text is not "none".
    unreadable = {"reason", "try", "run", "expect"} if item.get("note") == UNKNOWN else set()
    if item.get("try_unread"):
        unreadable.add("try")
    ref = str(item.get("ref") or "")
    reason = text_field(item, "reason", unreadable)
    why = f" ({clip(reason, 160)})" if reason not in (None, UNKNOWN) else ""
    check: Dict[str, Any] = {
        "summary": clip(f"{ref}: {item.get('title') or ''}", 120) + why,
        "ref": ref,
        "url": text_field(item, "url"),
        "title": text_field(item, "title"),
        "kind": text_field(item, "kind"),
        "group": GROUP_LABELS.get(owner_group(item), UNKNOWN),
        "since": text_field(item, "since"),
        "unblocks": [str(r) for r in item.get("unblocks") or []],
        "reason": reason,
        "try": _try_field(item, unreadable),
        "run": _run_field(item, unreadable),
        "expect": text_field(item, "expect", unreadable),
        "proof": [str(p) for p in item.get("proof") or []],
        "options": [{"label": label, "description": description}
                    for _answer, label, description in OWNER_OPTIONS.get(str(item.get("kind")), ())],
    }
    if not item.get("block"):
        check["note"] = (_NO_NOTE.get(str(item.get("note")), _NO_NOTE["missing"])
                         + " Open the issue to see what it needs.")
    return check


# ------------------------------------------------------------- a session's question


def question_answered(entries: List[Dict[str, Any]], call: Dict[str, Any]) -> bool:
    """Whether the call has had its answer: a paired result, or a separate
    ``tool_result`` naming it (the Chat pane's rule)."""
    if call.get("result") is not None:
        return True
    return any(e.get("kind") == "tool_result" and e.get("tool_use_id") == call.get("call_id") for e in entries)


def pending_questions(entries: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """The question calls a session waits on, oldest first: the order its
    terminal asks them in (the Chat pane's ``pendingDecisions``). One turn can
    hold several, since a call takes at most four questions and a longer round
    arrives as parallel calls. Another tool call between them is the same
    message's; a turn, or thinking, after them means the agent moved on."""
    waiting: List[Dict[str, Any]] = []
    for e in reversed(entries):
        if e.get("sidechain") or e.get("kind") in ("system", "tool_result"):
            continue
        if e.get("kind") != "tool_call":
            break
        is_question = (e.get("name") in QUESTION_TOOLS and isinstance(e.get("questions"), list)
                       and e["questions"] and e.get("call_id"))
        if is_question and not question_answered(entries, e):
            waiting.insert(0, e)
    return waiting


def round_questions(calls: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Every question of the calls, numbered across them from 1 in the order
    asked, each with its call's place (``group``) and its call id."""
    out: List[Dict[str, Any]] = []
    for group, call in enumerate(calls, start=1):
        for question in call["questions"]:
            if isinstance(question, dict):
                out.append({"number": len(out) + 1, "group": group, "call_id": str(call["call_id"]),
                            "question": question})
    return out


def recommended_index(question: Dict[str, Any]) -> Optional[int]:
    """The one option the asker marks as recommended (a ``recommended`` flag or
    a "(Recommended)" in its label), or ``None`` when none or several are."""
    found = [i for i, o in enumerate(question.get("options") or [])
             if isinstance(o, dict) and (o.get("recommended") is True
                                         or "(recommended)" in str(o.get("label") or "").lower())]
    return found[0] if len(found) == 1 else None


def session_question(question: Dict[str, Any]) -> Dict[str, Any]:
    """One question a session asks, as its Chat card shows it."""
    options = question.get("options")
    out = {
        "question": text_field(question, "question"),
        "options": _options(options) if isinstance(options, list) else UNKNOWN,
        "several_may_apply": bool(question.get("multiSelect")),
    }
    pick = recommended_index(question)
    if pick is not None:
        out["recommended"] = str(question["options"][pick].get("label") or "")
    return out


# --------------------------------------------------------------- a queue row


def queue_row(row: Dict[str, Any]) -> Dict[str, Any]:
    """A row of the chief's queue that waits on the owner."""
    return {
        "ref": text_field(row, "ref"),
        "repo": text_field(row, "repo"),
        "url": text_field(row, "ref_url"),
        "title": text_field(row, "title"),
        "status": text_field(row, "status"),
        "note": text_field(row, "note"),
    }

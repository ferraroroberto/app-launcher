"""Antigravity's ``ask_question`` tool, for the Chat pane and the Board.

Three pure halves, all over ``agy`` 1.5.29's conversation log
(``transcript_full.jsonl``) and terminal picker, probed against a live PTY
(evidence on the issue):

* **Reading the call.** The call is a ``PLANNER_RESPONSE`` tool call whose
  ``args`` are ``{"questions": [{"question": str, "options": [str],
  "is_multi_select": bool}]}``. The agent marks the option it recommends
  with a ``(Recommended) `` label prefix, and the picker shows it as written.
  :func:`questions_from_args` lifts that into the question-card shape
  :mod:`src.ask_user_question` uses, so one card renders both agents.

* **Reading the answer.** The call's result is the next non-planner
  ``MODEL`` step. Its text holds one ``A<i>: <answer>`` line per question,
  after the harness's timing header: the picked label, several labels and
  a write-in joined by ``", "`` on a multi-select, or ``User Skipped``.
  :func:`answers_from_result` maps it back to question text.

* **Answering.** :func:`answer_keystrokes` turns a Chat pick into the
  picker's keys. On a single-select question a digit picks that option and
  moves on, with no Enter. On a multi-select question a digit ticks that
  option, and Enter submits the question. The write-in row is digit
  ``n + 1``: it opens a text field, the text follows, and Enter confirms
  it. Esc skips the question. The last question's pick, Enter or Esc
  submits the round, so no arrow key is ever needed. That matters because
  a detached console types an arrow's ``ESC [ C`` as an Esc, which would
  skip the question instead.

:func:`pending_call` finds the call still waiting at a log tail's end. The
Board's ``awaiting-decision`` and the ``/answer`` route's send-time check
both use it.
"""

from __future__ import annotations

import json
import re
from typing import Any, Dict, Iterable, List, Optional

from src.ask_user_question import (
    ANSWER_CAP,
    LABEL_CAP,
    MAX_OPTIONS,
    MAX_QUESTIONS,
    QUESTION_CAP,
    Keystroke,
    typed_answer,
    valid_option,
)

TOOL_NAME = "ask_question"

RECOMMENDED_PREFIX = "(Recommended) "
SKIPPED_ANSWER = "User Skipped"
ESC = "\x1b"
ENTER = "\r"

_ANSWER_LINE_RE = re.compile(r"^A(\d+): ?(.*)$")
# The steps a planner call's result can never be: the user's own turn and
# the harness's plumbing. Anything else from the model is a result.
_NOT_A_RESULT = ("PLANNER_RESPONSE", "USER_INPUT")


def call_id(step_index: Any, index: int) -> str:
    """A call's id. The log carries none, so it is the step's index plus the
    call's place in that step: stable across reads, and shared by the Chat
    card and the send-time check."""
    return f"agy-{step_index}-{index}"


def _label(raw: Any) -> str:
    return str(raw or "").strip()[:LABEL_CAP] if isinstance(raw, (str, int, float)) else ""


def questions_from_args(args: Any) -> Optional[List[Dict[str, Any]]]:
    """The call's questions in the question-card shape, or ``None`` when
    the args aren't the shape this reader knows. The caller then keeps the
    generic tool row.

    The ``(Recommended) `` prefix comes off the label and becomes
    ``recommended: true``, so the card can mark it.
    """
    if not isinstance(args, dict) or not isinstance(args.get("questions"), list):
        return None
    out: List[Dict[str, Any]] = []
    for q in args["questions"][:MAX_QUESTIONS]:
        if not isinstance(q, dict) or not isinstance(q.get("options"), list) or not q["options"]:
            return None
        options = []
        for raw in q["options"][:MAX_OPTIONS]:
            label = _label(raw)
            if not label:
                return None
            recommended = label.startswith(RECOMMENDED_PREFIX)
            option: Dict[str, Any] = {
                "label": label[len(RECOMMENDED_PREFIX):].strip() if recommended else label,
                "description": "",
            }
            if recommended:
                option["recommended"] = True
            options.append(option)
        out.append({
            "question": str(q.get("question") or "").strip()[:QUESTION_CAP],
            "header": "",
            "multiSelect": bool(q.get("is_multi_select")),
            "options": options,
        })
    return out or None


def answers_from_result(text: Any, questions: Optional[List[Dict[str, Any]]]) -> Optional[Dict[str, str]]:
    """The result's answers keyed by question text, or ``None`` when it
    carries no ``A<i>:`` line. A skipped question is left out, so the card
    marks no option for it. ``text`` is the result after the timing header."""
    if not isinstance(text, str) or not questions:
        return None
    by_index: Dict[int, List[str]] = {}
    current: Optional[int] = None
    for line in text.splitlines():
        match = _ANSWER_LINE_RE.match(line)
        if match:
            current = int(match.group(1))
            by_index[current] = [match.group(2)]
        elif current is not None:
            by_index[current].append(line)
    if not by_index:
        return None
    out: Dict[str, str] = {}
    for i, q in enumerate(questions, start=1):
        answer = "\n".join(by_index.get(i, [])).strip()
        if not answer or answer == SKIPPED_ANSWER:
            continue
        # The picker reports the label as the agent wrote it.
        out[q["question"]] = answer.replace(RECOMMENDED_PREFIX, "")[:ANSWER_CAP]
    return out


def answer_keystrokes(questions: Any, answers: Any) -> List[Keystroke]:
    """The picker keystrokes for one answer per question, in order.

    ``questions`` is the call's own args (``args["questions"]`` as the log
    holds it, never the client's copy). ``answers`` has one entry per
    question: ``{"option": n}`` (1-based) or ``{"text": str}`` for a
    single-select question; ``{"options": [n, ...]}``, ``{"text": str}`` or
    both for a multi-select one; ``{"skip": true}`` for either.

    Raises :class:`ValueError` with a user-facing reason before a single key
    is built, so a malformed answer never becomes a half-typed one.
    """
    if not isinstance(questions, list) or not questions:
        raise ValueError("the question has no options to answer")
    if not isinstance(answers, list) or len(answers) != len(questions):
        raise ValueError(f"expected {len(questions)} answer(s), got "
                         f"{len(answers) if isinstance(answers, list) else 0}")
    keys: List[Keystroke] = []
    for i, (q, a) in enumerate(zip(questions, answers), start=1):
        options = q.get("options") if isinstance(q, dict) else None
        if not isinstance(options, list) or not options:
            raise ValueError(f"question {i} has no options")
        if not isinstance(a, dict):
            raise ValueError(f"answer {i} is not an object")
        count = len(options)
        # A digit is one keystroke: "10" would be "1" then "0".
        if count + 1 > 9:
            raise ValueError(f"question {i} has too many options to pick by number")
        if a.get("skip") is True:
            keys.append((ESC, False))
            continue
        text = typed_answer(a, i) if "text" in a else None
        if q.get("is_multi_select"):
            picks = a.get("options", [])
            if not isinstance(picks, list) or (not picks and text is None):
                raise ValueError(f"pick at least one option or type an answer for question {i}")
            if any(not valid_option(n, count) for n in picks) or len(set(picks)) != len(picks):
                raise ValueError(f"question {i} has an option out of range")
            keys.extend((str(n), False) for n in sorted(picks))
            if text is None:
                keys.append((ENTER, False))
            else:
                keys.extend([(str(count + 1), False), (text, True)])
            continue
        if text is not None:
            keys.extend([(str(count + 1), False), (text, True)])
            continue
        n = a.get("option")
        if not valid_option(n, count):
            raise ValueError(f"question {i} has an option out of range")
        keys.append((str(n), False))
    return keys


def plain_args(args: Any) -> Dict[str, Any]:
    """A call's args with ``transcript.jsonl``'s second JSON encode undone:
    the fallback flat log writes each value re-encoded, where
    ``transcript_full.jsonl`` writes it plain."""
    if not isinstance(args, dict):
        return {}
    out: Dict[str, Any] = {}
    for key, value in args.items():
        if isinstance(value, str) and value[:1] in ('"', "[", "{"):
            try:
                value = json.loads(value)
            except ValueError:
                pass
        out[key] = value
    return out


def _is_step(obj: Dict[str, Any]) -> bool:
    return "step_index" in obj and "type" in obj


def pending_call(objects: Iterable[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """The ``ask_question`` call still waiting at the end of an Antigravity
    log tail, as ``{"id", "name", "input"}``, or ``None``.

    Only the newest planner step that made tool calls counts. Its calls run
    in order and each result is one later non-planner ``MODEL`` step, so the
    results seen after it say how many of its calls are done. The question
    is pending when its own call is not among them. A later user turn means
    the round was cancelled. ``SYSTEM`` steps are plumbing and never answer
    a call. This reads only from that step on, so a tail window that cut
    off older calls cannot mis-pair it. Lines that are not Antigravity steps
    are ignored, so a Claude tail yields ``None``.
    """
    last: Optional[Dict[str, Any]] = None
    done = 0
    for obj in objects:
        if not isinstance(obj, dict) or not _is_step(obj):
            continue
        step_type = str(obj.get("type") or "")
        if step_type == "USER_INPUT":
            last = None
        elif step_type == "PLANNER_RESPONSE":
            if isinstance(obj.get("tool_calls"), list) and obj["tool_calls"]:
                last, done = obj, 0
        elif str(obj.get("source") or "") != "SYSTEM" and step_type not in _NOT_A_RESULT:
            done += 1
    if last is None:
        return None
    calls = last["tool_calls"]
    for index, call in enumerate(calls):
        if index < done:
            continue
        if isinstance(call, dict) and call.get("name") == TOOL_NAME:
            return {
                "id": call_id(last.get("step_index"), index),
                "name": TOOL_NAME,
                "input": plain_args(call.get("args")),
            }
        # An earlier call is still running: the question is not on screen yet.
        return None
    return None

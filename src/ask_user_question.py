"""Claude Code's ``AskUserQuestion`` tool, for the Chat pane.

Two halves, both pure:

* **Reading.** :func:`questions_from_input` / :func:`answers_from_result`
  lift the tool's structured payload out of a transcript line, sanitized and
  capped, so the Chat pane can render a question card instead of a folded
  ``AskUserQuestion`` / ``questions`` row. The input is the agent's own tool
  call (``{"questions": [{question, header, multiSelect, options: [{label,
  description}]}]}``); the answer is the ``toolUseResult.answers`` dict Claude
  Code writes beside the ``tool_result`` block — question text to the chosen
  label, several labels joined by ``", "`` for a multi-select, or the typed
  text for "Type something" (characterized across 67 answered and 19
  declined calls on the dev box; a declined call carries the string
  ``"User rejected tool use"`` instead, with ``is_error``).

* **Answering.** :func:`answer_keystrokes` turns a Chat pick into the
  keystrokes Claude Code's picker takes. Probed against a live Claude Code
  2.1.281 PTY and a detached console (evidence on the issue):

  - A digit is a **jump-select**: on a single-select question it picks that
    option *and* moves on — no Enter. On a multi-select one it toggles that
    option; Tab moves to the next question (or the Submit tab), and on a
    lone question to the in-list Submit row.
  - Option ``n + 1`` is "Type something": its digit focuses an inline text
    field, the text follows as ordinary keys, Enter confirms it.
  - More than one question ends on a "Review your answers" tab whose
    option ``1`` is "Submit answers".
  - A lone multi-select has no such tab (probed on 2.1.358, PTY): Enter on
    its Submit row records the answer at once. A digit there toggles that
    option, and after the Enter it lands in the composer.
  - The keys must arrive as **raw keystrokes**. The ``/input`` route frames
    text as a bracketed paste whenever the TUI has that mode on, and the
    picker ignores a pasted digit — the Enter ``/input`` sends after it then
    confirms whatever the cursor was on (the probe answered option 1 to a
    "2"). Hence a route of its own rather than ``/input``.
  - Each key in its own write: the picker reads one keystroke per input
    event, so ``"13"`` in one write is not "1 then 3".
  - A focused text field takes a whole text in one write, ``\\n`` as a line
    break (probed on 2.1.358 at 20,000 characters, PTY and detached console;
    the plan picker's feedback field the same at 3,000).

  Typed text on a **multi-select** question, probed against Claude Code
  2.1.316 over a PTY and a detached console (evidence on the issue):

  - The "Type something" digit only ticks that row: no field opens, the
    keys typed after it are dropped, and Enter toggles whatever row the
    cursor is on. The field takes text only with the cursor on its row.
  - Option digits toggle without moving the cursor off row 1, so they go
    first; then Ctrl+N (``\\x0e``) once per option walks the cursor to the
    text row. Typing there fills the field and ticks it.
  - Ctrl+N, not the down arrow: a detached console types each character as
    a key, so the arrow's ``ESC [ B`` would land as an Esc that cancels the
    picker. Ctrl+N moves the cursor the same on both paths.
  - Tab from the field moves to the in-list Submit/Next row, and Enter there
    goes on to the next question or the review tab, or records a lone
    question's answer. The agent receives the
    ticked labels and the typed text joined by ``", "``, exactly as a
    terminal answer.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

TOOL_NAME = "AskUserQuestion"

# Display caps. The tool's own schema bounds the shape (1-4 questions, 2-4
# options each), so these only stop a pathological payload from bloating a
# transcript page.
MAX_QUESTIONS = 4
MAX_OPTIONS = 8
QUESTION_CAP = 1_000
HEADER_CAP = 60
LABEL_CAP = 200
DESCRIPTION_CAP = 600
# A sanity ceiling far above a real typed answer, so a runaway client cannot
# flood a picker. The session-host paces a long write in small chunks, and every
# picker takes this much whole.
FREE_TEXT_MAX = 20_000
# A recorded answer shows the typed text in full, beside any ticked labels.
ANSWER_CAP = FREE_TEXT_MAX + 2_000
# Ctrl+N: the picker's cursor-down that survives a detached console's
# per-character key typing (see the module docstring).
CURSOR_DOWN = "\x0e"

# One step of an answer: ``(text, enter)`` — the text as raw keys, then an
# Enter as its own write when ``enter`` is true.
Keystroke = Tuple[str, bool]


def _text(value: Any, cap: int) -> str:
    return str(value or "").strip()[:cap] if isinstance(value, (str, int, float)) else ""


def questions_from_input(inputs: Any) -> Optional[List[Dict[str, Any]]]:
    """The tool input's questions, sanitized for display, or ``None`` when
    the input isn't the shape this reader knows — the caller then keeps the
    generic tool row, so an encoding change can never break the pane."""
    if not isinstance(inputs, dict) or not isinstance(inputs.get("questions"), list):
        return None
    out: List[Dict[str, Any]] = []
    for q in inputs["questions"][:MAX_QUESTIONS]:
        if not isinstance(q, dict):
            return None
        options = q.get("options")
        if not isinstance(options, list) or not options:
            return None
        clean = []
        for opt in options[:MAX_OPTIONS]:
            if not isinstance(opt, dict) or not _text(opt.get("label"), LABEL_CAP):
                return None
            clean.append({
                "label": _text(opt.get("label"), LABEL_CAP),
                "description": _text(opt.get("description"), DESCRIPTION_CAP),
            })
        out.append({
            "question": _text(q.get("question"), QUESTION_CAP),
            "header": _text(q.get("header"), HEADER_CAP),
            "multiSelect": bool(q.get("multiSelect")),
            "options": clean,
        })
    return out or None


def answers_from_result(tool_use_result: Any) -> Optional[Dict[str, str]]:
    """``toolUseResult.answers`` sanitized, or ``None`` when the line carries
    none (a declined call, another tool, an unknown encoding)."""
    if not isinstance(tool_use_result, dict):
        return None
    answers = tool_use_result.get("answers")
    if not isinstance(answers, dict):
        return None
    out = {
        _text(k, QUESTION_CAP): _text(v, ANSWER_CAP)
        for k, v in answers.items()
        if isinstance(k, str)
    }
    return out or None


def answer_keystrokes(questions: Any, answers: Any) -> List[Keystroke]:
    """The picker keystrokes for one answer per question, in order.

    ``questions`` is the call's own input (``input["questions"]`` as the agent
    wrote it — the server's copy, never the client's); ``answers`` has one
    entry per question: ``{"option": n}`` (1-based) or ``{"text": str}`` for a
    single-select question; ``{"options": [n, ...]}``, ``{"text": str}`` or
    both for a multi-select one.

    Raises :class:`ValueError` with a user-facing reason for anything else,
    before a single key is built — a malformed answer must never become a
    half-typed one.
    """
    if not isinstance(questions, list) or not questions:
        raise ValueError("the question has no options to answer")
    if not isinstance(answers, list) or len(answers) != len(questions):
        raise ValueError(f"expected {len(questions)} answer(s), got "
                         f"{len(answers) if isinstance(answers, list) else 0}")
    keys: List[Keystroke] = []
    # Only a several-question call ends on a review tab to submit from.
    review = len(questions) > 1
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
        if q.get("multiSelect"):
            picks = a.get("options", [])
            text = typed_answer(a, i) if "text" in a else None
            if not isinstance(picks, list) or (not picks and text is None):
                raise ValueError(f"pick at least one option or type an answer for question {i}")
            if any(not valid_option(n, count) for n in picks) or len(set(picks)) != len(picks):
                raise ValueError(f"question {i} has an option out of range")
            keys.extend((str(n), False) for n in sorted(picks))
            if text is None:
                # Tab moves on to the next question; a lone one only reaches
                # its Submit row, which needs the Enter.
                keys.append(("\t", not review))
                continue
            # Walk the cursor from row 1 to "Type something", type, then Tab
            # to the Submit/Next row and Enter it.
            keys.extend((CURSOR_DOWN, False) for _ in range(count))
            keys.append((text, False))
            keys.append(("\t", True))
            continue
        if "text" in a:
            text = typed_answer(a, i)
            keys.append((str(count + 1), False))
            keys.append((text, True))
            continue
        n = a.get("option")
        if not valid_option(n, count):
            raise ValueError(f"question {i} has an option out of range")
        keys.append((str(n), False))
    if review:
        keys.append(("1", False))
    return keys


def typed_answer(answer: Dict[str, Any], i: int) -> str:
    """Question ``i``'s typed answer, cleaned and length-checked."""
    text = clean_typed(answer.get("text"))
    if not text:
        raise ValueError(f"the typed answer for question {i} is empty")
    if len(text) > FREE_TEXT_MAX:
        raise ValueError(f"the typed answer for question {i} is over {FREE_TEXT_MAX} characters")
    return text


def clean_typed(raw: Any) -> str:
    """Typed text safe to send as keys: line breaks kept (every picker takes a
    ``\\n`` as a new line, not a submit), a tab as a space, and no other
    control character, which the picker would read as a key."""
    text = str(raw or "").replace("\r\n", "\n").replace("\r", "\n").replace("\t", " ")
    return "".join(c for c in text if c == "\n" or c.isprintable()).strip()


def valid_option(n: Any, count: int) -> bool:
    return isinstance(n, int) and not isinstance(n, bool) and 1 <= n <= count

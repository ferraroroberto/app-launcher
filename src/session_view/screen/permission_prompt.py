"""Claude Code's permission prompt, read off the live terminal screen.

A session that is not running with a no-prompt permission mode stops on this
prompt before a tool call its rules say to ask about. The transcript cannot
tell it from a long-running tool (the pending ``tool_use`` looks the same), so
the Board reads the screen the way the plan card does: the PTY capture
rendered through ``pyte`` at the PTY's own size
(:func:`src.session_view.screen.plan_picker.read_screen`).

What the prompt looks like (probed on Claude Code 2.1.336, 60 columns, and
read back from earlier captures)::

    ────────────────────────────────────────
     Bash command
     Run shell command
    ╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌
     │ python -c "print(11)"
    ╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌
     Rule Bash from command line arguments says to ask.
     Do you want to proceed?
     ❯ 1. Yes
       2. Yes, and don't ask again for ... (some prompts only)
       3. No

     Esc to cancel · Tab to amend

(2.1.353 writes it ``tab to amend · ctrl+x r to report unwanted prompt · esc to
cancel``, in lower case.)

The question also reads "Do you want to make this edit to <file>?" or
"Do you want to create <file>?". Keys, as probed: the digit of "Yes" approves
at once and the digit of "No" denies at once, with no Enter. A digit past the
last option only moves the highlight.

Pure. Whatever this module can't recognise is reported as such, and then
nothing is typed: the Board offers Open session only.
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional

from src.ask_user_question import Keystroke

TEXT_CAP = 4000
LABEL_CAP = 200

ALLOW = "allow"
DENY = "deny"
ANSWERS = (ALLOW, DENY)

ALLOW_LABEL = "Yes"
# Compared lower-cased: 2.1.353 writes the footer in lower case and puts the
# cancel hint last (``tab to amend · … · esc to cancel``), where it opened the
# footer before.
FOOTER_WORDS = "esc to cancel"

_CURSOR = "❯"  # ❯
_RULE = "─"  # ─, the prompt's top frame; the command box inside it is dashed
_QUESTION_RE = re.compile(r"^\s*(Do you want to \S.*\?)\s*$")
_OPTION_RE = re.compile(r"^(\s*)(" + _CURSOR + r"\s+)?(\d)\.\s*(\S.*)$")


def _norm(text: Any) -> str:
    return " ".join(str(text or "").split())


def _is_deny(label: str) -> bool:
    # "No" today; "No, and tell Claude what to do differently (esc)" on
    # earlier versions.
    return label == "No" or label.startswith("No,")


def _options(lines: List[str], start: int) -> tuple[List[Dict[str, Any]], int]:
    """The numbered options from ``start`` on, and the first row past them."""
    options: List[Dict[str, Any]] = []
    indent = 0
    i = start
    while i < len(lines):
        line = lines[i]
        m = _OPTION_RE.match(line)
        if m:
            options.append({"n": int(m.group(3)), "parts": [m.group(4).strip()],
                            "cursor": bool(m.group(2))})
            indent = m.start(4)
            i += 1
            continue
        lead = len(line) - len(line.lstrip())
        if options and line.strip() and lead >= indent:
            options[-1]["parts"].append(line.strip())
            i += 1
            continue
        break
    return options, i


def _footer(lines: List[str], start: int) -> str:
    """The footer under the options, lower-cased: the first non-blank row
    from ``start`` and the rows right under it, since a narrow terminal wraps
    it (and can split the cancel hint over two)."""
    rows = [line.strip() for line in lines[start:]]
    first = next((i for i, row in enumerate(rows) if row), None)
    if first is None:
        return ""
    kept: List[str] = []
    for row in rows[first:]:
        if not row:
            break
        kept.append(row)
    return " ".join(kept).lower()


def _block(lines: List[str], question_row: int) -> Optional[List[str]]:
    """The prompt's rows between its top rule and the question, one leading
    space dropped, as the terminal shows them; ``None`` when the rule is not
    on screen (a prompt taller than the terminal)."""
    top = next(
        (i for i in range(question_row - 1, -1, -1)
         if lines[i].strip() and set(lines[i].strip()) == {_RULE}),
        None,
    )
    if top is None:
        return None
    rows = [line[1:] if line.startswith(" ") else line for line in lines[top + 1:question_row]]
    while rows and not rows[0].strip():
        rows.pop(0)
    while rows and not rows[-1].strip():
        rows.pop()
    return rows


def parse_permission_prompt(lines: List[str]) -> Optional[Dict[str, Any]]:
    """The permission prompt on this screen, or ``None`` when none is up.

    A prompt is up when a "Do you want to …?" row is followed straight away
    by options numbered from 1 with the highlight on one of them. It is
    ``recognised`` only when its whole shape is the probed one: the top rule
    above it, a "Yes" first option, a "No" option, and the "Esc to cancel"
    footer under the options. Returns ``{"recognised", "title", "text",
    "question", "options": [{"n", "label"}], "cursor", "allow", "deny"}``,
    where ``allow`` and ``deny`` are the options to type (``None`` when
    missing) and ``text`` the prompt's body exactly as the screen shows it.
    """
    q = next((i for i in range(len(lines) - 1, -1, -1) if _QUESTION_RE.match(lines[i])), None)
    if q is None:
        return None
    raw, after = _options(lines, q + 1)
    if not raw or raw[0]["n"] != 1 or not any(o["cursor"] for o in raw):
        return None
    options = [{"n": o["n"], "label": " ".join(o["parts"])[:LABEL_CAP]} for o in raw]
    cursor = next(o["n"] for o in raw if o["cursor"])
    allow = next((o for o in options if o["n"] == 1 and o["label"] == ALLOW_LABEL), None)
    deny = next((o for o in options if _is_deny(o["label"])), None)
    footer = _footer(lines, after)
    block = _block(lines, q)
    numbered = [o["n"] for o in options] == list(range(1, len(options) + 1))
    recognised = bool(
        numbered and len(options) >= 2 and allow and deny and block
        and FOOTER_WORDS in footer
    )
    title = block[0].strip() if block else ""
    text = "\n".join(block[1:]).strip("\n").rstrip()[:TEXT_CAP] if block else ""
    return {
        "recognised": recognised,
        "title": title,
        "text": text,
        "question": _QUESTION_RE.match(lines[q]).group(1),
        "options": options,
        "cursor": cursor,
        "allow": allow if recognised else None,
        "deny": deny if recognised else None,
    }


class PromptChanged(Exception):
    """The screen doesn't show what the tap was for: a 409, never a retry."""


def answer_keys(prompt: Optional[Dict[str, Any]], answer: Any, option: Any,
                label: Any, title: Any, text: Any) -> List[Keystroke]:
    """The one key for an Allow once or Deny tap, checked against ``prompt``
    (the screen read at send time, never the client's copy).

    ``option`` and ``label`` are what the card showed for the tapped answer,
    ``title`` and ``text`` the prompt it showed. A different prompt that happens to
    carry the same labels is refused, so a tap never answers a prompt the
    owner did not read. Raises :class:`PromptChanged` when the screen no
    longer shows what was tapped, :class:`ValueError` for a malformed request;
    either way no key is built.
    """
    if answer not in ANSWERS:
        raise ValueError("answer must be allow or deny")
    if not isinstance(option, int) or isinstance(option, bool):
        raise ValueError("option must be a number")
    if prompt is None:
        raise PromptChanged("The permission prompt is no longer on the terminal, so nothing was sent")
    chosen = prompt.get(answer)
    if not prompt.get("recognised") or chosen is None:
        raise PromptChanged("The launcher can't read this prompt: answer it in the session")
    if (_norm(prompt.get("title")), _norm(prompt.get("text"))) != (_norm(title), _norm(text)):
        raise PromptChanged("The prompt changed on the terminal: nothing was sent, check it again")
    if chosen["n"] != option or _norm(chosen["label"]) != _norm(label):
        raise PromptChanged("The prompt's options changed on the terminal: nothing was sent")
    return [(str(option), False)]

"""Copilot CLI's ``ask_user`` tool, for the Chat pane's question card and the
``/answer`` route. Pure; the terminal side is :mod:`src.session_view.screen.copilot_ask_screen`.

Shapes probed on Copilot CLI 1.0.117 and 1.0.125:

- The call is ``{"message", "requestedSchema": {"properties": {...}}}``. A
  field is ``string`` with ``enum`` (+ ``enumNames``) or ``oneOf`` (``const`` /
  ``title``), ``array`` with ``items.enum`` or ``items.anyOf``, ``boolean``,
  plain ``string``, or ``number`` / ``integer``. ``required`` is dropped: an
  empty text or number is accepted.
- ``human_response.recorded``, written just before the call's
  ``tool.execution_complete``, carries the accepted values by field key in
  ``response.content`` and how it ended in ``response.action`` (``accept`` /
  ``decline`` / ``cancel``); ``success`` is true for all three.

The card draws the form in the question shape :mod:`src.ask_user_question`
uses, so one card answers Claude Code, Antigravity and Copilot: one question
per field, a choice list as its options, a text or number field as a question
with no options and only the typed row.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Dict, FrozenSet, Iterable, List, Optional, Tuple

TOOL_NAME = "ask_user"

MESSAGE_CAP = 4_000
TITLE_CAP = 200
DESCRIPTION_CAP = 600
LABEL_CAP = 300
ANSWER_CAP = 1_000
MAX_FIELDS = 12
MAX_OPTIONS = 20
# A typed answer goes to the agent as keystrokes: long enough for a real
# answer, short enough to stay one write.
FREE_TEXT_MAX = 500

SINGLE, MULTI, TEXT, NUMBER = "single", "multi", "text", "number"
_NUMBER_RE = re.compile(r"[+-]?\d+(\.\d+)?")


class AnswerError(ValueError):
    """The answer does not fit the question; worded for the reader."""


@dataclass(frozen=True)
class AskField:
    """One field of the form: ``values`` are what the agent receives for each
    of ``labels``, in the order both the card and the terminal list them."""

    key: str
    title: str
    description: str
    kind: str
    labels: Tuple[str, ...] = ()
    values: Tuple[Any, ...] = ()
    default: Any = None


@dataclass(frozen=True)
class AskForm:
    """``fields`` is empty when the card cannot represent the form."""

    message: str
    fields: Tuple[AskField, ...] = ()


@dataclass(frozen=True)
class Target:
    """What one field must show before Enter: 0-based rows, and the text its
    box must hold (``None``: the box is not part of the answer)."""

    rows: FrozenSet[int] = frozenset()
    text: Optional[str] = None


def squash(text: str) -> str:
    """Text without whitespace: the terminal wraps anywhere."""
    return "".join(text.split())


# --- Reading the call --------------------------------------------------------

def _pairs(spec: Dict[str, Any]) -> Optional[List[Tuple[Any, Any]]]:
    """``(label, value)`` for each option, or ``None`` for another shape."""
    listed = spec.get("oneOf", spec.get("anyOf"))
    if isinstance(listed, list):
        return [(o.get("title") or o.get("const"), o.get("const")) if isinstance(o, dict) else (None, None)
                for o in listed]
    values = spec.get("enum")
    names = spec.get("enumNames")
    if not isinstance(values, list):
        return None
    if names is None:
        names = values
    if not isinstance(names, list) or len(names) != len(values):
        return None
    return list(zip(names, values))


def _options(spec: Any) -> Optional[Tuple[Tuple[str, ...], Tuple[str, ...]]]:
    """``(labels, values)`` of a choice list, or ``None`` for another shape."""
    pairs = _pairs(spec) if isinstance(spec, dict) else None
    if not pairs or len(pairs) > MAX_OPTIONS:
        return None
    if any(not isinstance(x, str) or not x.strip() for pair in pairs for x in pair):
        return None
    labels = tuple(label for label, _ in pairs)
    # Two rows that read the same cannot be told apart on the screen.
    if len({squash(x) for x in labels}) != len(labels) or any(len(x) > LABEL_CAP for x in labels):
        return None
    return labels, tuple(value for _, value in pairs)


def _field(key: str, spec: Any) -> Optional[AskField]:
    """One schema property as a field, or ``None`` when the card can't show it."""
    if not isinstance(spec, dict):
        return None
    title, about = spec.get("title") or key, spec.get("description") or ""
    if not isinstance(title, str) or not isinstance(about, str):
        return None
    if not title.strip() or len(title) > TITLE_CAP:
        return None
    about, default, kind = about[:DESCRIPTION_CAP], spec.get("default"), spec.get("type")
    if kind == "boolean":
        return AskField(key, title, about, SINGLE, ("Yes", "No"), (True, False), default)
    if kind in ("number", "integer"):
        return AskField(key, title, about, NUMBER, default=default)
    if kind == "string" and not any(k in spec for k in ("enum", "oneOf", "anyOf")):
        return AskField(key, title, about, TEXT, default=default)
    if kind not in ("string", "array"):
        return None
    options = _options(spec if kind == "string" else spec.get("items"))
    if options is None:
        return None
    return AskField(key, title, about, SINGLE if kind == "string" else MULTI, *options, default)


def form_from_arguments(arguments: Any) -> AskForm:
    """The call's form. A form with any field the card cannot represent has
    no fields at all, so it is never answered in part."""
    if not isinstance(arguments, dict):
        return AskForm("")
    raw = arguments.get("message")
    message = raw.strip()[:MESSAGE_CAP] if isinstance(raw, str) else ""
    schema = arguments.get("requestedSchema")
    props = schema.get("properties") if isinstance(schema, dict) else None
    if not isinstance(props, dict) or not 1 <= len(props) <= MAX_FIELDS:
        return AskForm(message)
    fields = [_field(str(key), spec) for key, spec in props.items()]
    known = tuple(f for f in fields if f is not None)
    if len(known) != len(fields) or len({squash(f.title) for f in known}) != len(known):
        return AskForm(message)
    return AskForm(message, known)


def _question_text(form: AskForm, f: AskField) -> str:
    """A field's question on the card: a lone field asks the form's message,
    each of several its own title (titles are unique, so answers key on them)."""
    if len(form.fields) == 1:
        return form.message or f.title
    return f.title


def questions_for_card(form: AskForm) -> Optional[List[Dict[str, Any]]]:
    """The form in the question-card shape, or ``None`` when the card can't
    draw it (the caller then keeps the generic tool row)."""
    if not form.fields:
        return None
    lone = len(form.fields) == 1
    return [{
        "question": _question_text(form, f),
        # A lone field's title would only repeat its message's subject; several
        # fields carry the message once, on the entry.
        "header": f.title[:TITLE_CAP] if lone and form.message else "",
        "multiSelect": f.kind == MULTI,
        "options": [{"label": label, "description": ""} for label in f.labels],
    } for f in form.fields]


# --- How it was answered -----------------------------------------------------

def _position(f: AskField, value: Any) -> Optional[int]:
    """The 1-based option ``value`` is, or ``None``."""
    for i, known in enumerate(f.values, start=1):
        if type(known) is type(value) and known == value:
            return i
    return None


def answers_for_card(form: AskForm, content: Any) -> Dict[str, str]:
    """The accepted values as the card reads them: question text → the picked
    label, a multi-select's labels and typed text joined by ``", "``, or the
    typed text. A field left empty is left out."""
    content = content if isinstance(content, dict) else {}
    out: Dict[str, str] = {}
    for f in form.fields:
        value = content.get(f.key)
        values = value if isinstance(value, list) else [] if value is None else [value]
        parts = []
        for v in values:
            n = _position(f, v)
            text = f.labels[n - 1] if n else str(v).strip()
            if text:
                parts.append(text)
        if parts:
            out[_question_text(form, f)] = ", ".join(parts)[:ANSWER_CAP]
    return out


def response_answers(data: Any) -> Optional[Tuple[str, Dict[str, str]]]:
    """``(toolCallId, answers)`` of a ``human_response.recorded`` for an
    ``ask_user`` call, or ``None`` for another shape. The response repeats the
    call's message and schema, so a call already off the page still reads.
    Whether the values were accepted is the completion's to say
    (:func:`accepted`)."""
    if not isinstance(data, dict) or not data.get("toolCallId"):
        return None
    response = data.get("response")
    if not isinstance(response, dict) or response.get("responseKind") != TOOL_NAME:
        return None
    form = form_from_arguments(response)
    return str(data["toolCallId"]), answers_for_card(form, response.get("content"))


def accepted(data: Any) -> bool:
    """Whether a ``tool.execution_complete`` says the form was answered, not
    declined or cancelled (``success`` is true for all three)."""
    telemetry = data.get("toolTelemetry") if isinstance(data, dict) else None
    props = telemetry.get("properties") if isinstance(telemetry, dict) else None
    return isinstance(props, dict) and props.get("elicitation_action") == "accept"


# --- The call still waiting --------------------------------------------------

def pending_call(objects: Iterable[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """The one ``ask_user`` call a Copilot ``events.jsonl`` tail leaves waiting,
    as ``{"id", "name", "input"}``, or ``None``.

    A prompt or an abort after the call closes it, a sub-agent's own call is
    not the session's, and two calls waiting at once is ``None``: nothing here
    says which one the terminal shows. Lines that are not Copilot events are
    ignored, so a Claude or Antigravity tail yields ``None``.
    """
    waiting: Dict[str, Any] = {}
    for event in objects:
        data = event.get("data") if isinstance(event, dict) else None
        if not isinstance(data, dict) or data.get("parentToolCallId"):
            continue
        kind = event.get("type")
        if kind in ("user.message", "abort"):
            waiting.clear()
        elif kind == "tool.execution_start" and data.get("toolName") == TOOL_NAME:
            waiting[str(data.get("toolCallId") or "")] = data.get("arguments")
        elif kind == "tool.execution_complete":
            waiting.pop(str(data.get("toolCallId") or ""), None)
    if len(waiting) != 1:
        return None
    call_id, arguments = next(iter(waiting.items()))
    if not call_id:
        return None
    return {"id": call_id, "name": TOOL_NAME, "input": arguments if isinstance(arguments, dict) else {}}


# --- Checking an answer ------------------------------------------------------

def _typed(raw: Any, i: int, *, blank_ok: bool = False) -> str:
    """Field ``i``'s typed text as one line of printable characters: a control
    character would reach the form as a key."""
    joined = " ".join(str(raw or "").split())
    text = "".join(c for c in joined if c.isprintable()).strip()
    if not text and not blank_ok:
        raise AnswerError(f"the typed answer for question {i} is empty")
    if len(text) > FREE_TEXT_MAX:
        raise AnswerError(f"the typed answer for question {i} is over {FREE_TEXT_MAX} characters")
    return text


def _rows(picks: Any, count: int, i: int) -> FrozenSet[int]:
    ok = isinstance(picks, list) and all(
        isinstance(n, int) and not isinstance(n, bool) and 1 <= n <= count for n in picks
    )
    if not ok or len(set(picks)) != len(picks):
        raise AnswerError(f"question {i} has an option out of range")
    return frozenset(n - 1 for n in picks)


def _target(f: AskField, answer: Any, i: int, lone: bool) -> Target:
    if not isinstance(answer, dict):
        raise AnswerError(f"answer {i} is not an object")
    if f.kind in (TEXT, NUMBER):
        text = _typed(answer.get("text"), i, blank_ok=not lone)
        if f.kind == NUMBER and text and not _NUMBER_RE.fullmatch(text):
            raise AnswerError(f"the answer for question {i} must be a number")
        return Target(text=text)
    # The card sends a single-select pick as ``option``, a multi-select's as ``options``.
    picks = [answer["option"]] if "option" in answer else answer.get("options") or []
    rows = _rows(picks, len(f.labels), i)
    has_text = answer.get("text") is not None
    if f.kind == SINGLE and len(rows) + has_text != 1:
        raise AnswerError(f"pick one option or type an answer for question {i}")
    if not rows and not has_text:
        raise AnswerError(f"pick at least one option or type an answer for question {i}")
    return Target(rows=rows, text=_typed(answer["text"], i) if has_text else None)


def targets(form: AskForm, answers: Any) -> List[Target]:
    """One target per field, from the card's answers (``{"option": n}``,
    ``{"options": [n, ...]}`` and/or ``{"text": str}`` each). Raises
    :class:`AnswerError` before a single key is built: a malformed answer must
    never become a half-typed one."""
    if not form.fields:
        raise AnswerError("this question can only be answered in the terminal")
    if not isinstance(answers, list) or len(answers) != len(form.fields):
        raise AnswerError(f"expected {len(form.fields)} answer(s)")
    lone = len(form.fields) == 1
    return [_target(f, a, i, lone) for i, (f, a) in enumerate(zip(form.fields, answers), start=1)]

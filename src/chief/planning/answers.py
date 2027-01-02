"""Which of the chief's questions the Board already answered.

The answer sheet sends one message to the chief, and the chief removes
the items it has taken by rewriting its plan. Until it does, those questions
are answered: every surface hides them (the Board on every device, the tab
badge, the morning digest, the voice connector) and a second answer is never
sent.

Store: ``webapp/chief-answered.json``, gitignored, atomically replaced — the
launcher's own runtime state, beside :mod:`src.chief.pointer`'s sidecar. The
app never writes the chief's plan file; this is a separate record.

Shape: ``{"marks": {<item key>: {"ask", "answer", "owner", "version"}}}``.
An item's key is the chief's own ``id``, else its position in the list (the
sheet's ``itemKey``). A mark lasts while that key is still waiting under the
same wording and asked date, whatever else the chief rewrites; a question it
removes and asks again is a new ask. A position names no question for long, so
an id-less mark also ends when the plan's ``updated_at`` moves. Dead marks are
dropped when the plan is next read. ``owner`` is the answer job holding the
mark, so a send that fails gives the question back.

Degradation contract: a missing or corrupt file reads as no marks — never an
exception; a plan that can't be read keeps every mark. A failed write while
marking raises :class:`OSError` to the route, which says so.

How many questions still wait is counted here too, for the Board tab's
badge on every tab: :func:`unanswered_count` applies :func:`item_key`, the
Python twin of ``chief-keys.js``'s ``itemKey``. Both sides are pinned to one
shared fixture (``tests/fixtures/chief_question_keys.json``).
"""

from __future__ import annotations

import logging
import re
import threading
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Tuple

from src import runtime_files
from src._json_io import atomic_write_json, read_json_or
from src.chief.planning import plan as chief_plan

logger = logging.getLogger(__name__)

PROJECT_ROOT = Path(__file__).resolve().parents[3]

# Module-level so tests redirect it at a tmp_path (tests/conftest.py).
CHIEF_ANSWERED_FILE = PROJECT_ROOT / "webapp" / "chief-answered.json"

# A plan holds a handful of questions; these bound what one request can store.
MAX_IDS = 50
MAX_ID_LEN = 200

# Two devices answering at once must see each other's marks: one sends, not both.
# Re-entrant, since a plan read holds it across its own mark read.
_lock = threading.RLock()


def clean_ids(value: Any) -> Optional[List[str]]:
    """``value`` as a list of item keys, or ``None`` when it isn't a list of
    strings. Blank and duplicate keys drop; the list is capped at
    :data:`MAX_IDS` keys of :data:`MAX_ID_LEN` characters."""
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        return None
    ids: List[str] = []
    for raw in value:
        key = raw.strip()[:MAX_ID_LEN]
        if key and key not in ids:
            ids.append(key)
    return ids[:MAX_IDS]


def _read(path: Path) -> Dict[str, Dict[str, str]]:
    marks = read_json_or(path, {}, "chief answered marks", expect=dict).get("marks")
    if not isinstance(marks, dict):
        return {}
    return {k: v for k, v in marks.items() if isinstance(v, dict)}


def _write(path: Path, marks: Mapping[str, Mapping[str, str]]) -> None:
    runtime_files.make_dirs(path.parent)
    atomic_write_json(path, {"marks": dict(list(marks.items())[-MAX_IDS:])})


def _one_line(text: Any) -> str:
    return " ".join(str(text or "").split())


def _asks(plan: Mapping[str, Any]) -> Dict[str, Dict[str, str]]:
    """What is waiting now, by key: the question's wording, asked date and,
    for an id-less item, the plan version its position belongs to."""
    asks = {}
    for index, item in enumerate(plan.get("waiting_on_roberto") or []):  # term-name-exempt: the plan format's own field name
        question = _one_line(item.get("question") or item.get("text"))
        asks[item_key(item, index)] = {
            "ask": f"{item.get('asked_at') or ''} {question}",
            "question": question,
            "version": "" if item.get("id") else str(plan.get("updated_at") or ""),
        }
    return asks


def _live(plan: Mapping[str, Any], path: Path) -> Dict[str, Dict[str, str]]:
    """The marks that still answer something in ``plan``, dropping the rest
    from the file. Call under :data:`_lock`, with ``plan`` read under it too,
    so an older read never drops a newer mark."""
    marks = _read(path)
    if plan.get("state") not in ("ok", "empty"):
        return marks
    asks = _asks(plan)
    live = {
        key: mark for key, mark in marks.items()
        if key in asks and mark.get("ask") == asks[key]["ask"]
        and mark.get("version") == asks[key]["version"]
    }
    if len(live) != len(marks):
        try:
            _write(path, live)
        except OSError as exc:
            logger.warning("⚠️ spent chief answered marks not dropped: %s", exc)
    return live


def read_answered(plan: Mapping[str, Any], path: Optional[Path] = None) -> List[str]:
    """The keys of ``plan``'s questions that are already answered."""
    with _lock:
        return list(_live(plan, Path(path or CHIEF_ANSWERED_FILE)))


def record_answered(
    plan: Mapping[str, Any], ids: List[str], path: Optional[Path] = None
) -> List[str]:
    """Mark ``ids`` answered and return every answered key of ``plan``.

    A key that is not waiting marks nothing. Raises :class:`OSError` when the
    file can't be written.
    """
    target = Path(path or CHIEF_ANSWERED_FILE)
    with _lock:
        marks = _live(plan, target)
        asks = _asks(plan)
        for key in ids:
            if key in asks and key not in marks:
                marks[key] = {"ask": asks[key]["ask"], "version": asks[key]["version"],
                              "answer": "", "owner": ""}
        _write(target, marks)
    return list(marks)


# The "(2 of 3)" of the sheet's first line.
_COUNT = re.compile(r"^(Answers from the Board \()(\d+) of (\d+)\):")


def _answer_line(lines: List[str], key: str) -> Optional[int]:
    """Where a message answers question ``key``: the numbered line ending in
    its id, or for an id-less question the line numbered by its position."""
    for at, line in enumerate(lines):
        if line[:1].isdigit() and (
            line.startswith(f"{int(key) + 1}. ") if key.isdigit()
            else line.endswith(f" {{id: {key}}}")
        ):
            return at
    return None


def _without(lines: List[str], spans: List[Tuple[int, int]]) -> str:
    """The message less the answers in ``spans``; ``""`` once it answers nothing."""
    for start, end in sorted(spans, reverse=True):
        del lines[start:end]
    found = _COUNT.match(lines[0]) if lines else None
    if found:
        left = int(found.group(2)) - len(spans)
        if left <= 0:
            return ""
        total = int(found.group(3)) - len(spans)
        lines[0] = f"{found.group(1)}{left} of {total}):" + lines[0][found.end():]
    return "\n".join(lines)


def claim(
    plan: Mapping[str, Any], head: str, ids: List[str], owner: str,
    *, refuse_gone: bool, path: Optional[Path] = None,
) -> Tuple[str, List[Dict[str, str]]]:
    """Mark the questions ``head`` answers for job ``owner``, and take out of
    it the ones that must not be sent.

    Returns ``(head, refused)``, each refused ``{key, reason, answer}``:
    ``answered`` when another send holds the question (``answer`` is its line),
    ``gone`` (only with ``refuse_gone``) when the question the line answers no
    longer waits. A plan that can't be read refuses and marks nothing.
    Raises :class:`OSError` when the marks can't be written.
    """
    if not ids or plan.get("state") not in ("ok", "empty"):
        return head, []
    target = Path(path or CHIEF_ANSWERED_FILE)
    lines = head.split("\n")
    spans: List[Tuple[int, int]] = []
    refused: List[Dict[str, str]] = []
    with _lock:
        marks = _live(plan, target)
        asks = _asks(plan)
        for key in ids:
            at = _answer_line(lines, key)
            if at is None:  # not in this message, so nothing to mark or cut
                continue
            line = lines[at]
            ask = asks.get(key)
            # The id may since name another question: the line quotes its own.
            same = ask is not None and f"{ask['question']} \u2192 " in line
            held = marks.get(key)
            if same and held and held.get("owner") != owner:
                refused.append({"key": key, "reason": "answered", "answer": held.get("answer") or ""})
            elif not same and refuse_gone:
                refused.append({"key": key, "reason": "gone", "answer": ""})
            else:
                if same:
                    marks[key] = {"ask": ask["ask"], "version": ask["version"],
                                  "answer": line, "owner": owner}
                continue
            end = at + 1
            while end < len(lines) and lines[end][:1] == " ":  # its attached files
                end += 1
            spans.append((at, end))
        _write(target, marks)
    if refused:
        logger.info("ℹ️ chief answers refused: %s",
                    ", ".join(f"{r['key']} {r['reason']}" for r in refused))
    return (_without(lines, spans) if spans else head), refused


def release(owner: str, path: Optional[Path] = None) -> None:
    """Give back the questions job ``owner`` holds: its message did not go."""
    target = Path(path or CHIEF_ANSWERED_FILE)
    with _lock:
        marks = _read(target)
        kept = {k: v for k, v in marks.items() if v.get("owner") != owner}
        if len(kept) != len(marks):
            try:
                _write(target, kept)
            except OSError as exc:
                logger.warning("⚠️ chief answered marks not released: %s", exc)


def item_key(item: Mapping[str, Any], index: int) -> str:
    """A question's key: the chief's own ``id``, else its position in the
    list. The same rule as ``chief-keys.js``'s ``itemKey``."""
    return str(item.get("id") or "") or str(index)


def read_plan_with_answers(plan_file: Path, github_owner: str = "") -> Dict[str, Any]:
    """The chief's plan as :func:`src.chief.planning.plan.read_chief_plan` reads it; an
    ``ok`` plan also carries ``answered``, the keys any device already
    answered."""
    with _lock:
        plan = chief_plan.read_chief_plan(plan_file, github_owner)
        answered = read_answered(plan)
    if plan["state"] == "ok":
        plan["answered"] = answered
    return plan


def unanswered_count(plan: Mapping[str, Any]) -> Optional[int]:
    """How many of the plan's questions no device has answered yet, fleet-wide.

    ``None`` when the plan can't be read: unknown, never zero. A plan with
    nothing in it (``empty``) has no questions.
    """
    state = plan.get("state")
    if state == "empty":
        return 0
    if state != "ok":
        return None
    answered = set(plan.get("answered") or [])
    return sum(
        1 for index, item in enumerate(plan.get("waiting_on_roberto") or [])
        if item_key(item, index) not in answered
    )

"""Owner checks on the Board: shipped work to validate, and steps owed before a start.

fleet-config's ``owner_check`` package owns the two labels (``needs-validation``,
``needs-owner``), the comment block and every read and write of them
(fleet-config ``docs/owner-check.md``). This module runs that package's command
line with fleet-config's own venv, never re-reading the labels itself:

* ``list --json`` fills an in-memory cache, read by the 5 s Board poll for free.
  The list costs two ``gh`` calls per fleet repo, so it runs only beside the
  Board's GitHub refresh, in a background thread with a cooldown.
* ``clear`` answers Validated and Done: it removes the label and posts the
  cleared block carrying the answer.

The launcher keeps four marks of its own, in ``webapp/owner-check-marks.json``:
``later`` (a snooze, until :data:`SNOOZE_HOURS` pass; the Pending answer), ``problem``
(the owner reported one; the label stays until a fix ships and he validates),
``paused`` and ``closing`` (the owner asked the chief to pause the work or to close
the issue; the label stays until the chief acts). A marked item stays listed but
leaves the "needs you" count.

GitHub's label search trails a label change by minutes, so an item cleared here
is hidden for :data:`CLEARED_HIDE_SECONDS` even if the next list still returns it.

Degradation contract: a read that did not land is ``unknown``, never "none". A
never-filled cache says ``available: false``; a failed refresh keeps the older
items and sets ``error``; repos the list could not read come back in
``unknown``, so a count beside them is a lower bound.
"""

from __future__ import annotations

import json
import logging
import os
import subprocess
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple

from src import runtime_files
from src._json_io import atomic_write_json, read_json_or
from src.board.live.state import parse_utc_iso
from src.board.owner import owner_try
from src.clients import github as github_client
from src.subprocess_flags import NO_WINDOW

logger = logging.getLogger(__name__)

PROJECT_ROOT = Path(__file__).resolve().parents[3]

# Module-level so tests redirect it at a tmp_path (tests/conftest.py).
MARKS_FILE = PROJECT_ROOT / "webapp" / "owner-check-marks.json"

VALIDATE_AFTER = "validate-after"
BEFORE_START = "before-start"

LATER = "later"
PROBLEM = "problem"
PAUSED = "paused"
CLOSING = "closing"
VALIDATED = "validated"
DONE = "done"
PENDING = "pending"
PAUSE = "pause"
CLOSE = "close"

# A list item's ``note``: whether its block carries the owner's exact step, and
# if there is no block, why (fleet-config docs/owner-check.md "Readers").
NOTE_COMPLETE = "complete"
NOTE_NO_RUN = "no-run"
NOTE_MISSING = "missing"
NOTE_STATES = (NOTE_COMPLETE, NOTE_NO_RUN, NOTE_MISSING, "unrepairable", "unknown")

# What each kind can be answered with; the sheet offers the same set.
ANSWERS: Dict[str, Tuple[str, ...]] = {
    VALIDATE_AFTER: (VALIDATED, PROBLEM),
    BEFORE_START: (DONE, PENDING, PAUSE, CLOSE),
}
# The mark an answer that leaves the label in place writes; Pending is the snooze.
_MARK_OF = {PAUSE: PAUSED, CLOSE: CLOSING}
# The text the cleared block's `answer` field carries.
_CLEAR_TEXT = {VALIDATED: "validated by owner", DONE: "done by owner"}

# Later snoozes an item for a day: back on the next morning's look.
SNOOZE_HOURS = 20
# A reported problem, a pause or a close request waits on someone else; a month
# without a result drops the mark.
PROBLEM_MARK_DAYS = 30
# GitHub's issue-list index can lag a label removal by minutes.
CLEARED_HIDE_SECONDS = 15 * 60
# The fleet-wide list: two gh calls per repo, six in flight, a 60 s cap each.
LIST_TIMEOUT_SECONDS = 240
CLEAR_TIMEOUT_SECONDS = 90
# Refreshes no closer than this, however often the Board's GitHub refresh runs.
REFRESH_COOLDOWN_SECONDS = 60
# The longest answer text the sheet takes (answer-item.js ANSWER_TEXT_MAX, pinned
# equal). Over it the answer is refused, never cut: a cut note would land on
# GitHub looking whole.
ANSWER_TEXT_MAX = 20000
# Files one answer may carry (the sheet caps an item at the same). The server
# sees only this count, never a file name or path: GitHub gets one fixed line
# built from the number.
ATTACHMENTS_MAX = 5

_lock = threading.Lock()
_cache: Dict[str, Any] = {
    "fetched_at": None,
    "items": [],
    "unknown": [],
    "error": None,
    "refreshing": False,
}
_last_refresh_started: Optional[float] = None
_refresh_thread: Optional[threading.Thread] = None
# ref -> monotonic time it was cleared from here.
_cleared: Dict[str, float] = {}
# ref -> (monotonic time read, (section title, quoted lines) or None for "the issue has none").
_derived: Dict[str, Tuple[float, Optional[Tuple[str, List[str]]]]] = {}
# Owner checks whose issue sits outside Waiting on you, as of the last Board build.
_uncounted: frozenset[str] = frozenset()
# An issue's text is re-read after this, so an edited acceptance list shows up.
DERIVE_TTL_SECONDS = 6 * 3600
# Module-level so tests replace the one gh read.
_fetch_body = github_client.issue_body


class OwnerCheckError(RuntimeError):
    """fleet-config's owner_check could not run, or a write did not land."""


def _now_iso(now: Optional[datetime] = None) -> str:
    moment = now or datetime.now(timezone.utc)
    return moment.isoformat(timespec="seconds").replace("+00:00", "Z")


# ------------------------------------------------------------------ the root

def fleet_root(projects_dir: str) -> Optional[str]:
    """The folder that holds the repos, what a note's ``<root>`` stands for.

    None when it cannot be confirmed (unset, relative or not a folder), so Copy
    says so instead of pasting a guess.
    """
    raw = str(projects_dir or "").strip()
    path = Path(raw)
    try:
        if raw and path.is_absolute() and path.is_dir():
            return str(path)
        why = "the projects folder is not an existing absolute path"
    except OSError as exc:
        why = str(exc)
    # Debug, not warning: the 5 s Board poll comes through here.
    logger.debug("fleet root not confirmed: %s", why)
    return None


# ------------------------------------------------------------------ the CLI

def _cli_argv(fleet_config_dir: str) -> List[str]:
    """fleet-config's venv python and the owner_check CLI, or OwnerCheckError."""
    if not str(fleet_config_dir or "").strip():
        raise OwnerCheckError("the fleet-config folder is not set in Settings")
    root = Path(fleet_config_dir)
    script = root / "skills" / "_lib" / "owner_check" / "cli.py"
    python = root / ".venv" / "Scripts" / "python.exe"
    if not script.is_file():
        raise OwnerCheckError("this fleet-config checkout has no owner_check package")
    if not python.is_file():
        raise OwnerCheckError("fleet-config's .venv is missing")
    return [str(python), str(script)]


def _run_cli(fleet_config_dir: str, args: Sequence[str], timeout: float) -> Tuple[int, str]:
    """Run one owner_check command; ``(exit code, stdout)``. Tests replace this."""
    argv = _cli_argv(fleet_config_dir) + list(args)
    try:
        proc = subprocess.run(
            argv,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            creationflags=NO_WINDOW,
            env=_utf8_env(),
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise OwnerCheckError(f"owner_check {args[0]} did not run: {exc}") from exc
    if proc.returncode != 0 and not proc.stdout.strip():
        detail = (proc.stderr or "").strip().splitlines()
        raise OwnerCheckError(
            f"owner_check {args[0]} exited {proc.returncode}: {detail[-1] if detail else 'no output'}"
        )
    return proc.returncode, proc.stdout


def _utf8_env() -> Dict[str, str]:
    env = dict(os.environ)
    env["PYTHONUTF8"] = "1"
    return env


def _run_lines(raw: Any) -> List[Dict[str, str]]:
    """The ``run`` lines with a command to show, as ``{"where", "text"}``."""
    lines = []
    for line in raw if isinstance(raw, list) else []:
        if not isinstance(line, dict):
            continue
        text = str(line.get("text") or "").strip()
        if text:
            lines.append({"where": str(line.get("where") or ""), "text": text})
    return lines


def _note_state(raw: Dict[str, Any], run: List[Dict[str, str]], expect: str) -> str:
    """The list's ``note``, else read off the fields a checkout without it prints."""
    note = raw.get("note")
    if note in NOTE_STATES:
        return str(note)
    if not raw.get("block"):
        return NOTE_MISSING
    return NOTE_COMPLETE if run and expect else NOTE_NO_RUN


def _clean_item(raw: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """One list row as the Board shows it, or None for a row it can't place."""
    repo = str(raw.get("repo") or "").strip()
    number = raw.get("number")
    kind = raw.get("kind")
    if not repo or not isinstance(number, int) or kind not in ANSWERS:
        return None
    proof = raw.get("proof")
    recorded = str(raw.get("try") or "")
    generic = owner_try.is_generic(recorded)
    run = _run_lines(raw.get("run"))
    expect = str(raw.get("expect") or "").strip()
    return {
        "ref": f"{repo}#{number}",
        "repo": repo,
        "number": number,
        "title": str(raw.get("title") or ""),
        "url": str(raw.get("url") or ""),
        "state": str(raw.get("state") or ""),
        "kind": kind,
        # A label with no readable block is listed with why, never hidden.
        "block": bool(raw.get("block")),
        "note": _note_state(raw, run, expect),
        # The exact step the owner copies, and what success looks like.
        "run": run,
        "expect": expect,
        "reason": str(raw.get("reason") or ""),
        # The back-fill boilerplate never travels as a Try: "generic" says the
        # recorded one was it, and try_lines/try_from carry what the issue itself
        # offers instead (filled in by _apply_derived / _derive_missing).
        "try": "" if generic else recorded,
        "try_generic": generic,
        "try_lines": [],
        "try_from": "",
        # True until the issue's text has answered whether it offers one.
        "try_unread": generic,
        "proof": [str(p) for p in proof if str(p).strip()] if isinstance(proof, list) else [],
        "since": str(raw.get("since") or ""),
    }


def read_items(fleet_config_dir: str) -> Dict[str, Any]:
    """``{"items", "unknown"}`` from ``owner_check list --json``; OwnerCheckError
    when the list did not run or printed nothing it could parse."""
    _code, out = _run_cli(fleet_config_dir, ["list", "--json"], LIST_TIMEOUT_SECONDS)
    try:
        data = json.loads(out)
    except ValueError as exc:
        raise OwnerCheckError(f"owner_check list printed unparseable JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise OwnerCheckError("owner_check list printed no object")
    items = [it for it in (_clean_item(r) for r in data.get("items") or [] if isinstance(r, dict)) if it]
    unknown = [
        {"repo": str(u.get("repo") or "?"), "reason": str(u.get("reason") or "")}
        for u in data.get("unknown") or [] if isinstance(u, dict)
    ]
    return {"items": items, "unknown": unknown}


# ------------------------------------------------------------------ the cache

def _apply_derived(items: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Fill ``try_lines`` / ``try_from`` from the derive cache; the generic items
    it has no fresh answer for are returned, to be fetched."""
    tick = time.monotonic()
    missing = []
    with _lock:
        for item in items:
            if not item["try_generic"]:
                continue
            hit = _derived.get(item["ref"])
            if hit is None or tick - hit[0] > DERIVE_TTL_SECONDS:
                missing.append(item)
            else:
                item["try_unread"] = False
                if hit[1]:
                    item["try_from"], item["try_lines"] = hit[1][0], list(hit[1][1])
    return missing


def _derive_missing(missing: List[Dict[str, Any]], github_owner: str) -> None:
    """Read each missing issue's body and quote its Try into the live cache.

    A body that did not read is not cached and leaves the item as it was, so the
    next refresh tries again; a body with no usable section is cached as "none".
    """
    for item in missing:
        try:
            body = _fetch_body(github_owner, item["repo"], item["number"])
        except github_client.GhError as exc:
            logger.warning("⚠️ owner check %s: issue body not read: %s", item["ref"], exc)
            continue
        found = owner_try.derive(body)
        with _lock:
            _derived[item["ref"]] = (time.monotonic(), found)
            for live in _cache["items"]:
                if live["ref"] == item["ref"]:
                    live["try_unread"] = False
                    if found:
                        live["try_from"], live["try_lines"] = found[0], list(found[1])
        logger.info(
            "ℹ️ owner check %s: %s", item["ref"],
            f"Try quoted from '{found[0]}' ({len(found[1])} lines)" if found else "no Try in the issue's text",
        )


def refresh(fleet_config_dir: str, github_owner: str = "") -> Dict[str, Any]:
    """Read the list now and replace the cache; a failure keeps the older items.

    With ``github_owner`` set, old checks that only carry the back-fill's generic
    Try then get a quoted one from their issue's text (see :mod:`owner_try`).
    """
    fetched_at = _now_iso()
    try:
        result = read_items(fleet_config_dir)
    except OwnerCheckError as exc:
        logger.warning("⚠️ owner checks: list failed: %s", exc)
        with _lock:
            _cache.update(error=str(exc), refreshing=False)
        return snapshot()
    # The whole fleet unreadable is no read at all: keep what was there.
    if any(u["repo"] == "*" for u in result["unknown"]):
        reason = next(u["reason"] for u in result["unknown"] if u["repo"] == "*")
        logger.warning("⚠️ owner checks: fleet repo list unreadable: %s", reason)
        with _lock:
            _cache.update(error=reason, refreshing=False)
        return snapshot()
    missing = _apply_derived(result["items"])
    with _lock:
        _cache.update(
            fetched_at=fetched_at, items=result["items"], unknown=result["unknown"],
            error=None, refreshing=bool(missing and github_owner),
        )
    logger.info(
        "✅ owner checks: %d items, %d repos unreadable, %d need a Try read",
        len(result["items"]), len(result["unknown"]), len(missing),
    )
    if missing and github_owner:
        # The list is already visible; the bodies fill in as they are read.
        try:
            _derive_missing(missing, github_owner)
        finally:
            with _lock:
                _cache["refreshing"] = False
    return snapshot()


def start_refresh(
    fleet_config_dir: str, github_owner: str = "", *, now: Optional[float] = None
) -> bool:
    """Refresh in a background thread unless one runs or ran within the cooldown."""
    global _last_refresh_started, _refresh_thread
    tick = time.monotonic() if now is None else now
    with _lock:
        if _cache["refreshing"]:
            return False
        if _last_refresh_started is not None and tick - _last_refresh_started < REFRESH_COOLDOWN_SECONDS:
            return False
        _cache["refreshing"] = True
        _last_refresh_started = tick
    thread = threading.Thread(
        target=refresh, args=(fleet_config_dir, github_owner), name="owner-checks-refresh", daemon=True
    )
    thread.start()
    _refresh_thread = thread
    return True


def join_refresh(timeout: float) -> bool:
    """Wait for the background refresh; ``False`` when it still runs after ``timeout``."""
    thread = _refresh_thread
    if thread is None:
        return True
    thread.join(timeout)
    return not thread.is_alive()


def _recently_cleared(ref: str, tick: float) -> bool:
    at = _cleared.get(ref)
    return at is not None and tick - at < CLEARED_HIDE_SECONDS


def snapshot(*, now: Optional[datetime] = None, marks_path: Optional[Path] = None) -> Dict[str, Any]:
    """The Board's ``owner_checks`` section: the cached items with their marks."""
    moment = now or datetime.now(timezone.utc)
    tick = time.monotonic()
    marks = live_marks(read_marks(marks_path), moment)
    with _lock:
        cache = dict(_cache)
        items = [dict(it) for it in cache["items"] if not _recently_cleared(it["ref"], tick)]
    for item in items:
        mark = marks.get(item["ref"])
        item["mark"] = mark["mark"] if mark else None
        item["mark_at"] = mark["at"] if mark else None
        item["mark_until"] = mark.get("until") if mark else None
    return {
        "available": cache["fetched_at"] is not None,
        "fetched_at": cache["fetched_at"],
        "error": cache["error"],
        "refreshing": cache["refreshing"],
        "unknown": list(cache["unknown"]),
        "items": items,
    }


def needs_count(snap: Optional[Dict[str, Any]] = None) -> Optional[int]:
    """Owner checks waiting on the owner, or ``None`` before a list has landed.

    Marked items (snoozed, problem, pause, close) are not waiting. The Board tab's badge reads
    this off the sessions poll; ``None`` is unknown, never zero, and mirrors the
    web client's ``ownerNeedsCount``.
    """
    snap = snapshot() if snap is None else snap
    if not snap["available"]:
        return None
    with _lock:
        uncounted = _uncounted
    return sum(1 for item in snap["items"] if not item["mark"] and item["ref"] not in uncounted)


def set_uncounted(refs: Iterable[str]) -> None:
    """The refs the Board's last build left out of Your turn's count.

    An open owner check counts only while its issue sits in the Backlog's
    Waiting on you bucket (``backlog_buckets.owner_counts``); the sessions
    poll has no backlog to place it by, so it reads the Board's last answer.
    """
    global _uncounted
    with _lock:
        _uncounted = frozenset(refs)


def reset_owner_cache() -> None:
    """Test helper: the pristine never-fetched cache."""
    global _last_refresh_started
    with _lock:
        _cache.update(fetched_at=None, items=[], unknown=[], error=None, refreshing=False)
        _last_refresh_started = None
        _cleared.clear()
        _derived.clear()
    set_uncounted(())


def _forget(ref: str) -> None:
    with _lock:
        _cleared[ref] = time.monotonic()
        _cache["items"] = [it for it in _cache["items"] if it["ref"] != ref]


# ------------------------------------------------------------------ the marks

def read_marks(path: Optional[Path] = None) -> Dict[str, Dict[str, Any]]:
    """``{ref: {"mark", "at", "until"?}}``; missing or corrupt reads as none."""
    target = Path(path or MARKS_FILE)
    raw = read_json_or(target, {}, "owner-check marks", expect=dict)
    return {
        str(ref): mark for ref, mark in raw.items()
        if isinstance(mark, dict) and mark.get("mark") in (LATER, PROBLEM, PAUSED, CLOSING)
    }


def live_marks(marks: Dict[str, Dict[str, Any]], now: datetime) -> Dict[str, Dict[str, Any]]:
    """The marks still in force: an ended snooze and an old problem drop."""
    kept = {}
    for ref, mark in marks.items():
        if mark["mark"] == LATER:
            until = parse_utc_iso(mark.get("until"))
            if until is None or until <= now:
                continue
        else:
            at = parse_utc_iso(mark.get("at"))
            if at is None or now - at > timedelta(days=PROBLEM_MARK_DAYS):
                continue
        kept[ref] = mark
    return kept


def _write_mark(ref: str, mark: Optional[Dict[str, Any]], path: Optional[Path], now: datetime) -> None:
    target = Path(path or MARKS_FILE)
    with _lock:
        marks = live_marks(read_marks(target), now)
        if mark is None:
            marks.pop(ref, None)
        else:
            marks[ref] = mark
        runtime_files.make_dirs(target.parent)
        atomic_write_json(target, marks)


# ------------------------------------------------------------------ answers

def _split_ref(ref: str) -> Tuple[str, int]:
    repo, sep, num = str(ref).partition("#")
    if not sep or not repo or not num.isdigit():
        raise ValueError(f"expected <repo>#<N>, got {ref!r}")
    return repo, int(num)


def validate_answer(raw: Any) -> Dict[str, Any]:
    """One answer from the sheet, checked; ValueError says what is wrong."""
    if not isinstance(raw, dict):
        raise ValueError("an answer must be an object")
    ref = str(raw.get("ref") or "").strip()
    repo, number = _split_ref(ref)
    kind = raw.get("kind")
    answer = raw.get("answer")
    if kind not in ANSWERS:
        raise ValueError(f"{ref}: unknown kind {kind!r}")
    if answer not in ANSWERS[kind]:
        raise ValueError(f"{ref}: {kind} cannot be answered {answer!r}")
    text = " ".join(str(raw.get("text") or "").split())
    if len(text) > ANSWER_TEXT_MAX:
        raise ValueError(f"{ref}: the note is {len(text)} characters; the limit is {ANSWER_TEXT_MAX}")
    if answer == PROBLEM and not text:
        raise ValueError(f"{ref}: a problem needs its description")
    return {
        "ref": ref, "repo": repo, "number": number, "kind": kind, "answer": answer, "text": text,
        "attachments": _attachment_count(ref, raw.get("attachments")),
    }


def _attachment_count(ref: str, raw: Any) -> int:
    """How many files the answer carries: a whole number from 0 to ATTACHMENTS_MAX."""
    if raw is None:
        return 0
    if isinstance(raw, bool) or not isinstance(raw, int) or not 0 <= raw <= ATTACHMENTS_MAX:
        raise ValueError(f"{ref}: attachments must be a whole number from 0 to {ATTACHMENTS_MAX}")
    return raw


def attachments_line(count: int) -> str:
    """The only trace of attached files that reaches GitHub, built from the count alone."""
    if count <= 0:
        return ""
    return f"{count} attachment{'' if count == 1 else 's'} kept locally"


def problem_comment(text: str, today: str, attachments: int = 0) -> str:
    """The comment a reported problem posts on the issue."""
    kept = attachments_line(attachments)
    return f"**Owner validation found a problem** ({today})\n\n{text}\n" + (f"\n{kept}\n" if kept else "")


def answer(
    fleet_config_dir: str,
    ans: Dict[str, Any],
    *,
    comment: Callable[[str, int, str], None],
    marks_path: Optional[Path] = None,
    now: Optional[datetime] = None,
) -> None:
    """Apply one validated answer; OwnerCheckError when its write did not land.

    ``comment(repo, number, body)`` posts a plain comment (the launcher's ``gh``).
    """
    moment = now or datetime.now(timezone.utc)
    ref = ans["ref"]
    if ans["answer"] == PENDING:
        until = moment + timedelta(hours=SNOOZE_HOURS)
        _write_mark(ref, {"mark": LATER, "at": _now_iso(moment), "until": _now_iso(until)}, marks_path, moment)
        logger.info("ℹ️ owner check %s pending, snoozed until %s", ref, _now_iso(until))
        return
    if ans["answer"] in (PAUSE, CLOSE):
        # The chief acts on these (the message the sheet sends it); the launcher only
        # takes the item off the owner's count meanwhile.
        _write_mark(ref, {"mark": _MARK_OF[ans["answer"]], "at": _now_iso(moment)}, marks_path, moment)
        logger.info("ℹ️ owner check %s: %s asked of the chief", ref, ans["answer"])
        return
    if ans["answer"] == PROBLEM:
        comment(
            ans["repo"], ans["number"],
            problem_comment(ans["text"], moment.strftime("%Y-%m-%d"), ans.get("attachments", 0)),
        )
        _write_mark(ref, {"mark": PROBLEM, "at": _now_iso(moment)}, marks_path, moment)
        logger.info("ℹ️ owner check %s: problem reported", ref)
        return
    # A typed "works" validates with its text kept as the answer's note.
    said = _CLEAR_TEXT[ans["answer"]] + (f": {ans['text']}" if ans.get("text") else "")
    kept = attachments_line(ans.get("attachments", 0))
    if kept:
        said += f" ({kept})"
    code, out = _run_cli(fleet_config_dir, ["clear", ref, "--answer", said], CLEAR_TIMEOUT_SECONDS)
    if code != 0 or "CLEARED=unknown" in out:
        line = next((ln for ln in out.splitlines() if ln.startswith("CLEARED=")), out.strip()[:200])
        raise OwnerCheckError(f"{ref}: the clear did not land ({line})")
    _write_mark(ref, None, marks_path, moment)
    _forget(ref)
    logger.info("✅ owner check %s cleared: %s", ref, said)

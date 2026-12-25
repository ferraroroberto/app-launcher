"""The proof judge: a fresh model reads a Done card's proof against its issue.

When a Done card has a stored proof report (:mod:`src.board.proof.proof_reports`)
and no verdict on file (:mod:`src.board.proof.proof_verdicts`), one background
worker reads the report's screenshots, the issue's acceptance criteria and the
PR's gate result and diff size, and asks the local-llm-hub for a structured
verdict: each criterion met or not, plus any doubt. Only a doubt needs the owner.

What starts it: the GitHub refresh (the Board's TTL-gated view refresh and the
↻ tap) and "Show earlier", once their Done list is read. The 5 s Board poll
only reads verdicts and never starts a judge. One worker runs at a time and
judges one PR after another, because each judge is a model call with images
that can take minutes; it runs on its own named thread so it never holds a
route pool's worker for that long.

A lane can also ask for one PR's verdict before merge
(``POST /api/board/proof/{repo}/{pr}/judge``, :func:`judge_on_demand`), so a
doubt blocks its own merge. The verdict it stores is the one the Done card
shows; the refresh never judges a PR with an ``ok`` or ``doubt`` on file.

The hub reads images only on its Anthropic-shape ``/v1/messages`` route, on
the Claude subscription path (fleet-config ``docs/agents/local-llm-hub-usage.md``),
so :data:`JUDGE_MODEL` is a Claude id. Anything the judge cannot do (the hub
unreachable, the report unreadable or without screenshots, a reply that is not
a verdict, a gh read that failed) is stored as ``not_judged`` with its reason,
never as ``ok``. The report is only read; nothing is written under ``.proof``.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import json
import logging
import re
import threading
from dataclasses import dataclass, field
from html.parser import HTMLParser
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from src.board.proof import proof_reports, proof_verdicts
from src.clients import github as github_client
from src.clients import hub_url, llm

logger = logging.getLogger(__name__)

# The hub's alias for its current Sonnet: a version bump on the hub never
# strands the judge on a retired id, and Sonnet reads screenshots well enough.
JUDGE_MODEL = "claude_sonnet"
# A model call with several phone-size screenshots, on a cold CLI start.
JUDGE_TIMEOUT_S = 300.0
JUDGE_MAX_TOKENS = 1500
# The after screenshots sent per judge; a report of eight legs fits whole.
MAX_IMAGES = 8
# Caps on what a card quotes, so one long reply cannot crowd the Board.
_MAX_DOUBTS = 5
_QUOTE_MAX = 280
_MAX_CRITERIA = 30
_ISSUE_TEXT_MAX = 6000

_GATE = re.compile(r"GATE-RESULT:\s*(PASS|FAIL)", re.IGNORECASE)
_CHECKBOX = re.compile(r"^\s*[-*]\s+\[[ xX]\]\s+(.+?)\s*$")
_HEADING = re.compile(r"^\s*#{1,6}\s+(.*?)\s*$")
_FENCE = re.compile(r"^```(?:json)?\s*|\s*```$")
_VIEWPORTS = ("phone", "tablet", "desktop")
_THEMES = ("light", "dark")

SYSTEM_PROMPT = (
    "You check whether a merged UI change matches its issue, by looking only at the "
    "screenshots of the app after the change. You get the issue's acceptance criteria and "
    "the screenshots, each labelled with the state it shows and its viewport and theme. "
    "For each criterion say whether the screenshots show it met (true), not met (false), or "
    "cannot show it either way (null, for example a docs or backend criterion). Then list "
    "doubts: anything visibly wrong in a screenshot even if no criterion names it, such as "
    "clipped or overlapping text, a stray fragment, a broken layout, unreadable contrast or a "
    "theme that did not apply. Quote what you see and on which screenshot, in one sentence "
    "each. Never invent a doubt to seem thorough. Reply with JSON only, no prose and no code "
    'fence: {"criteria": [{"criterion": "...", "met": true, "note": "..."}], '
    '"doubts": ["..."], "summary": "one sentence"}.'
)


@dataclass
class Shot:
    phase: str
    leg: str
    section: str
    data: str


@dataclass
class Report:
    title: str = ""
    shots: List[Shot] = field(default_factory=list)


class _ReportParser(HTMLParser):
    """Reads ``ui_proof``'s page: per ``<section>`` its heading, per ``<h3>`` a leg, its ``<img>``s."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.report = Report()
        self._section = ""
        self._leg = ""
        self._grab: Optional[str] = None
        self._text: List[str] = []

    def handle_starttag(self, tag: str, attrs: List[Tuple[str, Optional[str]]]) -> None:
        if tag == "section":
            self._section, self._leg = "", ""
        elif tag in ("h1", "h2", "h3", "li"):
            self._grab, self._text = tag, []
        elif tag == "img":
            values = dict(attrs)
            src = values.get("src") or ""
            prefix = "data:image/png;base64,"
            if values.get("alt") in ("before", "after") and src.startswith(prefix):
                self.report.shots.append(
                    Shot(str(values["alt"]), self._leg, self._section, src[len(prefix):]))

    def handle_data(self, data: str) -> None:
        if self._grab:
            self._text.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag != self._grab:
            return
        text = " ".join("".join(self._text).split())
        self._grab = None
        if tag == "h1":
            self.report.title = text
        elif tag == "h3":
            self._leg = text.replace("·", "").replace("  ", " ").strip()
        elif text:
            self._section = f"{self._section}; {text}" if self._section else text


def parse_report(page: str) -> Report:
    """The report's title and screenshots (base64 PNG, valid only), each with its criterion."""
    parser = _ReportParser()
    parser.feed(page)
    parser.close()
    report = parser.report
    good = []
    for shot in report.shots:
        try:
            base64.b64decode(shot.data, validate=True)
        except (binascii.Error, ValueError):
            continue
        good.append(shot)
    report.shots = good
    return report


def matrix(shots: Sequence[Shot]) -> str:
    """``"phone and desktop, light and dark"`` from the legs the shots cover."""
    words = " ".join(s.leg for s in shots).lower().split()
    views = [v for v in _VIEWPORTS if v in words]
    themes = [t for t in _THEMES if t in words]
    return ", ".join(" and ".join(group) for group in (views, themes) if group)


def acceptance_criteria(body: str) -> List[str]:
    """The checklist under the issue's "Acceptance criteria" heading; else every checklist item."""
    lines = body.splitlines()
    inside, found, every = False, [], []
    for line in lines:
        heading = _HEADING.match(line)
        if heading:
            inside = "acceptance" in heading.group(1).lower()
            continue
        item = _CHECKBOX.match(line)
        if item:
            every.append(item.group(1))
            if inside:
                found.append(item.group(1))
    return found or every


def gate_result(pr_body: str) -> Optional[str]:
    """``PASS`` or ``FAIL`` from the PR body's ``GATE-RESULT:`` line; ``None`` when it has none."""
    match = _GATE.search(pr_body or "")
    return match.group(1).upper() if match else None


def build_question(report: Report, criteria: Sequence[str], issue_body: str,
                   images: Sequence[Shot]) -> str:
    parts = [f"Change: {report.title or 'untitled'}"]
    if criteria:
        parts.append("Acceptance criteria:\n" + "\n".join(f"- {c}" for c in criteria))
    else:
        parts.append("The issue has no checklist; its text:\n" + issue_body[:_ISSUE_TEXT_MAX])
    labels = [f"Screenshot {i + 1}: {s.section or 'captured state'} ({s.leg or 'unlabelled'})"
              for i, s in enumerate(images)]
    parts.append("The screenshots, in order:\n" + "\n".join(labels))
    return "\n\n".join(parts)


def _clip(text: Any) -> str:
    clean = " ".join(str(text or "").split())
    return clean if len(clean) <= _QUOTE_MAX else clean[: _QUOTE_MAX - 1] + "…"


def read_reply(reply: str) -> Optional[Dict[str, Any]]:
    """The verdict object out of the model's reply; ``None`` when it is not one."""
    text = _FENCE.sub("", reply.strip())
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        data = json.loads(text[start:end + 1])
    except ValueError:
        return None
    if not isinstance(data, dict) or not isinstance(data.get("criteria", []), list) \
            or not isinstance(data.get("doubts", []), list):
        return None
    return data


def verdict_from(data: Dict[str, Any]) -> Dict[str, Any]:
    """``ok`` or ``doubt`` from a parsed reply; an unmet criterion is a doubt."""
    judged = [c for c in data.get("criteria") or [] if isinstance(c, dict)]
    visible = [c for c in judged if isinstance(c.get("met"), bool)]
    doubts = [_clip(d) for d in data.get("doubts") or [] if str(d or "").strip()]
    for c in visible:
        if c["met"] is False:
            note = f" ({_clip(c.get('note'))})" if c.get("note") else ""
            doubts.append(_clip(f"Not met: {c.get('criterion')}{note}"))
    return {
        "state": proof_verdicts.DOUBT if doubts else proof_verdicts.OK,
        "summary": _clip(data.get("summary")),
        "doubts": doubts[:_MAX_DOUBTS],
        "criteria_met": sum(1 for c in visible if c["met"] is True),
        "criteria_total": len(visible),
        # Each criterion's own result, for a reader that asks which one failed.
        "criteria": [
            {"criterion": _clip(c.get("criterion")),
             "met": c["met"] if isinstance(c.get("met"), bool) else None,
             "note": _clip(c.get("note"))}
            for c in judged[:_MAX_CRITERIA]
        ],
    }


def _not_judged(reason: str, **facts: Any) -> Dict[str, Any]:
    return {"state": proof_verdicts.NOT_JUDGED, "reason": reason, **facts}


def judge(owner: str, projects_dir: str, hub_url: str, repo: str, issue: int, pr: int,
          ask: Optional[Callable[..., str]] = None) -> Dict[str, Any]:
    """One PR's verdict. Never raises: a failure is ``not_judged`` with its reason."""
    facts: Dict[str, Any] = {"issue": issue}
    path = proof_reports.report_path(repo, pr, projects_dir)
    if path is None:
        return _not_judged("the proof report could not be found", **facts)
    try:
        report = parse_report(path.read_text(encoding="utf-8", errors="replace"))
    except OSError as exc:
        return _not_judged(f"the proof report could not be read ({type(exc).__name__})", **facts)
    facts.update(shots=len(report.shots), matrix=matrix(report.shots))
    try:
        pr_info = github_client.pr_facts(owner, repo, pr)
        issue_text = github_client.issue_body(owner, repo, issue)
    except github_client.GhError as exc:
        logger.warning("⚠️ proof judge %s#%s: gh read failed: %s", repo, pr, exc)
        return _not_judged("GitHub could not be read", **facts)
    facts.update(gate=gate_result(pr_info["body"]), additions=pr_info["additions"],
                 deletions=pr_info["deletions"])
    images = [s for s in report.shots if s.phase == "after"][:MAX_IMAGES]
    if not images:
        return _not_judged("the proof report holds no after screenshots", **facts)
    criteria = acceptance_criteria(issue_text)
    try:
        reply = (ask or llm.ask_with_images)(hub_url, JUDGE_MODEL, SYSTEM_PROMPT,
                    build_question(report, criteria, issue_text, images),
                    [s.data for s in images], feature="proof-judge",
                    max_tokens=JUDGE_MAX_TOKENS, timeout=JUDGE_TIMEOUT_S)
    except llm.LlmSkipped as exc:
        # The client already logged why, once.
        return _not_judged(f"the model hub has no model for it ({exc})", **facts)
    except llm.LlmError as exc:
        logger.warning("⚠️ proof judge %s#%s: hub call failed: %s", repo, pr, exc)
        cause = "unreachable" if exc.status == 503 else f"status {exc.status}"
        return _not_judged(f"the model hub did not answer ({cause})", **facts)
    data = read_reply(reply)
    if data is None:
        return _not_judged("the model's reply was not a verdict", **facts)
    return {**verdict_from(data), **facts}


class _Worker:
    """Single flight: one thread takes the cards handed in and judges them, one PR at a time.

    Cards handed in while it works wait for its next pass, one entry per
    ``repo#PR``, so a refresh every few minutes never piles up duplicate work.
    """

    def __init__(self, spawn: Optional[Callable[[Callable[[], None]], None]] = None) -> None:
        self._lock = threading.Lock()
        self._pending: Dict[Tuple[str, int], Dict[str, Any]] = {}
        self._draining = False
        self._spawn = spawn or _spawn_thread

    def submit(self, cards: Sequence[Dict[str, Any]],
               run: Callable[[List[Dict[str, Any]]], None]) -> bool:
        """Hand ``cards`` to the worker; ``True`` when this call started its thread."""
        with self._lock:
            for card in cards:
                if isinstance(card.get("pr"), int):
                    self._pending[(str(card.get("repo") or ""), card["pr"])] = dict(card)
            start = bool(self._pending) and not self._draining
            if start:
                self._draining = True
        if start:
            self._spawn(lambda: self._drain(run))
        return start

    def _drain(self, run: Callable[[List[Dict[str, Any]]], None]) -> None:
        while True:
            with self._lock:
                if not self._pending:
                    self._draining = False
                    return
                batch = list(self._pending.values())
                self._pending.clear()
            try:
                run(batch)
            except Exception:  # noqa: BLE001 — a failed pass must not stop the worker
                logger.exception("❌ proof judge pass failed")


def _spawn_thread(target: Callable[[], None]) -> None:
    threading.Thread(target=target, name="board-proof-judge", daemon=True).start()


_worker = _Worker()


def due_jobs(cards: Sequence[Dict[str, Any]], projects_dir: str,
             now: Optional[float] = None) -> List[Tuple[str, int, int]]:
    """``(repo, issue, pr)`` of each card with a stored proof and no verdict, or one due a retry."""
    jobs = []
    for card in cards:
        repo, pr, issue = str(card.get("repo") or ""), card.get("pr"), card.get("number")
        if not (isinstance(pr, int) and isinstance(issue, int)):
            continue
        if not proof_verdicts.is_due(proof_verdicts.get(repo, pr), now):
            continue
        if proof_reports.report_path(repo, pr, projects_dir) is None:
            continue
        jobs.append((repo, issue, pr))
    return jobs


def annotate(items: List[Dict[str, Any]], projects_dir: str) -> List[Dict[str, Any]]:
    """Done cards with their proof state and, once judged, the proof judge's verdict.

    A doubt the lane merged over is shown as ``doubt-unresolved``; the stored
    verdict stays ``doubt``, so the owner answers it like any other.
    """
    cards = proof_verdicts.attach(proof_reports.annotate(items, projects_dir))
    for card in cards:
        verdict = card.get("verdict")
        if not verdict or verdict["state"] != proof_verdicts.DOUBT:
            continue
        over = proof_reports.merged_over_doubt(card["repo"], card["proof_pr"], projects_dir)
        if over:
            verdict["state"] = proof_verdicts.DOUBT_UNRESOLVED
        elif over is None:
            verdict["merge_record"] = "unknown"
    return cards


def judge_now(cfg: Any, repo: str, issue: int, pr: int) -> Dict[str, Any]:
    """Judge ``repo#pr`` now and store the verdict; returns the stored row.

    Always judges, whatever is on file: a lane that fixed a doubt asks again.
    A failed store raises :class:`OSError`.
    """
    logger.info("ℹ️ proof judge: judging %s#%s (issue #%s) on demand", repo, pr, issue)
    verdict = judge(cfg.github_owner, cfg.projects_dir, hub_url.base_url(cfg), repo, issue, pr)
    return proof_verdicts.put(repo, pr, verdict)


async def judge_on_demand(cfg: Any, repo: str, issue: int, pr: int) -> Dict[str, Any]:
    """:func:`judge_now` on a thread of its own.

    A judge is a model call with images that can take minutes, so it never
    holds a route pool's worker; the caller awaits its result.
    """
    loop = asyncio.get_running_loop()
    done: asyncio.Future = loop.create_future()

    def settle(result: Any, exc: Optional[BaseException]) -> None:
        if done.cancelled():
            return
        if exc is not None:
            done.set_exception(exc)
        else:
            done.set_result(result)

    def run() -> None:
        try:
            result: Any = judge_now(cfg, repo, issue, pr)
        except BaseException as exc:  # noqa: BLE001 — handed to the awaiting route
            loop.call_soon_threadsafe(settle, None, exc)
            return
        loop.call_soon_threadsafe(settle, result, None)

    threading.Thread(target=run, name="board-proof-judge-now", daemon=True).start()
    return await done


def start(cfg: Any, cards: Sequence[Dict[str, Any]]) -> None:
    """Hand the Done cards to the judge; its thread judges each stored proof that has no verdict.

    Cheap enough for any caller: no file is read here, the worker's thread
    decides which cards need a judge.
    """
    def run(batch: List[Dict[str, Any]]) -> None:
        for repo, issue, pr in due_jobs(batch, cfg.projects_dir):
            logger.info("ℹ️ proof judge: judging %s#%s (issue #%s)", repo, pr, issue)
            try:
                verdict = judge(cfg.github_owner, cfg.projects_dir, hub_url.base_url(cfg), repo, issue, pr)
                proof_verdicts.put(repo, pr, verdict)
            except Exception:  # noqa: BLE001 — one PR's failure must not stop the others
                logger.exception("❌ proof judge failed on %s#%s", repo, pr)

    _worker.submit(cards, run)

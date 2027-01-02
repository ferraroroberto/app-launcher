"""Board tab — the fleet kanban's data plane.

    GET  /api/board                       → the five computed columns (token-gated)
    GET  /api/board/done?days_back=N      → issues closed on one earlier local day
                                            (token-gated)
    GET  /api/board/proof/{repo}/{pr}     → a merged UI PR's stored visual-proof report
                                            (Tailscale + passkey)
    GET  /api/board/chief-plan            → the chief's plan + answered marks (token-gated)
    POST /api/board/chief/answered        → record answered questions
                                            (Tailscale + passkey)
    POST /api/board/chief-plan/prune      → clear the plan's merged rows through
                                            fleet-config's writer (Tailscale + passkey)
    POST /api/board/github/refresh        → run the gh searches now, and start the
                                            owner-check list's and the CI sweep's
                                            refresh (token-gated)
    POST /api/board/answers               → store the answer sheet's answers, apply them
                                            after (board_owner.py; Tailscale + passkey)
    POST /api/board/issues/file           → file a GitHub issue, nothing spawned
                                            (token-gated; the delegate token's one write)
    GET  /api/board/sessions/{sid}/exchange → last user↔assistant exchange
                                            (Tailscale + passkey — transcript text)
    POST /api/board/issues/start          → spawn /issue-start|yolo <N> in the
                                            issue's repo (Tailscale + passkey)

Split into modules by concern, like ``jobs.py`` and ``sessions.py``: the
fleet-chief lifecycle and its settings routes (``/api/board/chief/*``) live in
:mod:`app.webapp.routers.board.board_chief`, mounted here via ``include_router`` so
``app/webapp/server.py`` still registers one ``board.router``. The spawn-then-
type mechanics both route modules share (readiness, quiescence, framing, the
per-launch model selector) live in :mod:`app.webapp.routers.board.board_spawn`, which
neither imports the other through.

``GET /api/board`` is the 5s poll target, so it does only cheap work: the live
session list from the session-host, one state-file read, one jobs-runs walk
(all in worker threads, gathered concurrently) and a pure memory read of the
GitHub cache. The ``gh`` subprocesses run in a background refresh: the ↻ tap's
POST, or, when a visible Board tab's poll carries the view header, the one
server-wide refresh :mod:`src.board.view_refresh` starts once per TTL however
many tabs are open. Column assembly is pure logic in :mod:`src.board`.

The board + refresh routes are read-only repo/session metadata — the same gate
class as ``GET /api/claude-code/sessions`` (bearer token, no passkey). The
drill-down exchange and issue-start routes are terminal-grade and get
the passkey gate in ``middleware._terminal_guard_level``; the reply proxy
lives beside its session siblings in ``routers/sessions.py``.

Issue-start is injection-safe by construction: the positional prompt is built
**server-side** as ``/issue-<mode> <N>`` with ``mode`` allowlisted and ``N``
int-validated, so the string that reaches the session-host's unquoted
``cmd /c`` line can never contain a metacharacter. An optional dispatch brief
keeps that property: its text goes to a launcher-owned file and only
the uuid-named path rides the prompt as ``--brief <path>``.
"""

from __future__ import annotations

import asyncio
import functools
import logging
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response

from app.webapp import supervisor
from app.webapp.chief_fallback import managed_sids
from app.webapp.hot_poll import FRESH_DEADLINE_S, BuildSteps, hot_poll, session_poll
from app.webapp.quota_cache import rate_limits_cache, read_quota_lines
from app.webapp.route_pools import BOARD_FILES, OUTBOUND, SESSION_HOST, run_on
from app.webapp.routers._helpers import (
    attach_provider_web_urls,
    audit_session_start_and_maybe_mirror,
    maybe_json,
    safe_int,
    spawn_launcher_session,
)
from app.webapp.routers.board import (
    board_chief,
    board_lane,
    board_next,
    board_owner,
    board_playbooks,
    board_reads,
)
from app.webapp.routers.board.board_spawn import (
    SESSION_HOST_UNREACHABLE,
    _agent_and_flags,
    _resolve_repo_entry,
    applied_effort,
    dispatch_effort,
    prompt_argument,
    read_live_sessions,
    refresh_agy_catalog,
    requested_effort,
    type_launch_line,
)
from src import agents, audit, board, fleet_scope
from src.board import morning_digest, view_refresh
from src.board.cards import answer_jobs, backlog_buckets, card_summary, lane_steer
from src.board.cards.exchange import resolve_exchange, unavailable
from src.board.ci import ci_runs
from src.board.live import active_issue_claims
from src.board.owner import owner_checks, owner_sessions
from src.board.proof import proof_judge, proof_reports
from src.chief.lanes import dispatch_brief
from src.chief.planning import answers as chief_answers
from src.chief.planning import plan as chief_plan
from src.chief.planning import plan_prune
from src.clients import github as github_client
from src.clients import session as session_client
from src.jobs.history import snapshot as jobs_snapshot
from src.launching.flags import build_claude_flags
from src.launching.launcher import open_local_terminal_window, spawn_claude_session
from src.safe_files.safe_redact import redact
from src.session_view.files.outbox import HTML_CSP, HTML_MEDIA
from src.usage import antigravity_quota, auto_switch
from src.usage import quota as quota_usage
from src.webapp_config import WebappConfig

logger = logging.getLogger(__name__)
router = APIRouter()
router.include_router(board_chief.router)
router.include_router(board_owner.router)
router.include_router(board_playbooks.router)
router.include_router(board_lane.router)
router.include_router(board_next.router)
router.include_router(board_reads.router)

_quota_refresh_gate = quota_usage.RefreshGate()
_quota_refresh_task: asyncio.Task[str] | None = None


def _github_section(snap: Dict[str, Any]) -> Dict[str, Any]:
    """``available`` says whether the GitHub-sourced columns are real.

    ``False`` means the cache has never been filled in this process (a
    webapp restart empties it), so an empty Backlog/Done is *unknown*, not
    zero — the same ``available`` contract as ``sessions_state`` and
    ``active_issues``. ``error`` is orthogonal: set with ``available: True``
    it means the last refresh failed and the lists are the older good data.
    """
    fetched_at = snap.get("fetched_at")
    return {
        "available": fetched_at is not None,
        "fetched_at": fetched_at,
        "error": snap.get("error"),
        # The open-issue search filled GitHub's 1000-result ceiling, so the
        # Backlog may be missing issues: said on the Board, never hidden.
        "truncated": bool(snap.get("truncated")),
    }


def _refresh_finished(task: asyncio.Task[str]) -> None:
    global _quota_refresh_task
    _quota_refresh_gate.finish()
    _quota_refresh_task = None
    try:
        outcome = task.result()
    except Exception:  # pragma: no cover - asyncio owns unexpected task failures
        logger.exception("Codex quota refresh task failed")
        return
    logger.info("ℹ️ Codex quota refresh: %s", outcome)


def _maybe_refresh_codex(cfg: WebappConfig, rate_limits: Dict[str, Any]) -> None:
    """Schedule one canonical refresh without blocking a five-second poll."""
    global _quota_refresh_task
    if rate_limits.get("harness") != "codex" or rate_limits.get("state") == "available":
        return
    if not _quota_refresh_gate.begin():
        return
    try:
        _quota_refresh_task = asyncio.create_task(
            run_on(OUTBOUND,
                quota_usage.refresh_codex,
                Path(cfg.fleet_config_dir),
                Path(cfg.rate_limits_file).parent,
            )
        )
    except Exception:
        _quota_refresh_gate.finish()
        raise
    _quota_refresh_task.add_done_callback(_refresh_finished)


def _refresh_codex_for_lines(
    cfg: WebappConfig, quota_lines: List[Dict[str, Any]]
) -> None:
    """Keep Codex fresh even while Claude is the selected harness.

    The compact rows always show Codex, so the native collector cannot be
    scheduled off the *selected* view alone — pointing the model picker at
    Claude would otherwise leave Codex's row permanently stale.
    """
    for line in quota_lines:
        if line.get("harness") == "codex":
            _maybe_refresh_codex(cfg, line)
            return


@router.get("/api/board")
async def get_board(request: Request, fresh: bool = False, view: bool = False) -> Dict[str, Any]:
    """The five columns + source health, cheap enough for the 5s poll.

    ``fresh=1`` waits up to :data:`FRESH_DEADLINE_S` for a build; the phone's poll keeps 1.5 s.
    Built through :class:`app.webapp.hot_poll.HotPoll`: ``stale``
    is ``true`` when the build ran past its deadline and this is the last
    good board, ``age_seconds`` old (``generated_at`` says when it was built).
    """
    cfg: WebappConfig = request.app.state.webapp_config
    # ``view=1``: a caller with no tab to send the header (the voice connector) counts as a view.
    if view or request.headers.get(view_refresh.VIEW_HEADER) == "1":
        view_refresh.on_view(request.app.state, cfg)
    poll = hot_poll(request.app.state, "GET /api/board")
    payload = await poll.get(functools.partial(_build_board_payload, cfg), FRESH_DEADLINE_S if fresh else None)
    # fleet_root: what Copy puts in place of an owner step's ``<root>``; null is unknown.
    return supervisor.with_parts(payload, request.app.state, fleet_root=owner_checks.fleet_root(cfg.projects_dir))


# How far back "Show earlier" reaches: a week of catching up, one ``gh`` search per day.
_DONE_DAYS_BACK_MAX = 7


@router.get("/api/board/done")
async def get_board_done(request: Request, days_back: int = 1) -> Dict[str, Any]:
    """Issues closed on one earlier local day, for the Done lane's "Show earlier".

    ``days_back=1`` is yesterday on this host's clock, a local calendar day (see
    :func:`github_client.local_day_window`). One ``gh`` search per tap, never on
    the 5 s poll; the day's stored proofs then go to the proof judge.
    """
    if not 1 <= days_back <= _DONE_DAYS_BACK_MAX:
        raise HTTPException(
            status_code=400, detail=f"days_back must be between 1 and {_DONE_DAYS_BACK_MAX}")
    cfg: WebappConfig = request.app.state.webapp_config
    day = date.today() - timedelta(days=days_back)
    try:
        items = await run_on(OUTBOUND, github_client.search_done_on, cfg.github_owner, day)
    except github_client.GhError as exc:
        logger.warning(f"⚠️ gh done search for {day.isoformat()} failed: {exc}")
        raise HTTPException(status_code=502, detail=f"gh could not read that day: {redact(exc)}")
    items = await run_on(BOARD_FILES, proof_judge.annotate, items, cfg.projects_dir)
    proof_judge.start(cfg, items)
    return {"days_back": days_back, "day": day.isoformat(), "items": items}


@router.get("/api/board/proof/{repo}/{pr}")
async def get_board_proof(request: Request, repo: str, pr: int) -> Response:
    """One merged UI PR's visual-proof report, read from the repo's .proof folder.

    Screenshots of the real app, so it is terminal-grade content behind the
    Tailscale + passkey gate (``middleware._TERMINAL_GUARD_RULES``) and never
    leaves this machine. The HTML is self-contained; it is served under the
    scriptless CSP the outbox uses, so opening it directly runs nothing. The
    store is read-only here. A missing report is a 404, whatever the reason.
    """
    cfg: WebappConfig = request.app.state.webapp_config
    path = await run_on(BOARD_FILES, proof_reports.report_path, repo, pr, cfg.projects_dir)
    if path is None:
        raise HTTPException(status_code=404, detail="no proof report for that PR")
    try:
        body = await run_on(BOARD_FILES, path.read_bytes)
    except OSError as exc:
        logger.warning("⚠️ proof report %s#%s unreadable: %s", repo, pr, exc)
        raise HTTPException(status_code=404, detail="no proof report for that PR")
    return Response(
        content=body,
        media_type=HTML_MEDIA,
        headers={
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": HTML_CSP,
        },
    )


async def _build_board_payload(cfg: WebappConfig, steps: BuildSteps) -> Dict[str, Any]:
    active_issues_file = Path(cfg.sessions_state_file).with_name("active-issues.json")
    # No quota here: both tabs' usage meters read ``/api/rate-limits``,
    # one endpoint, so the two can never show different readings.
    live_read, state, active_issues, job_cards, sent_answers = await asyncio.gather(
        steps.run("read_live_sessions", read_live_sessions, cfg.session_host_port),
        steps.run("read_sessions_state", board.read_sessions_state, Path(cfg.sessions_state_file)),
        steps.run("read_active_issues", board.read_active_issues, active_issues_file),
        steps.run("jobs_attention", board.jobs_attention),
        steps.run("read_answer_jobs", answer_jobs.snapshot),
    )
    github = github_client.snapshot()
    live, live_error = live_read

    live = board_chief._reconcile_chief_labels(live, state["rows"])
    # Claim owner liveness: an unreadable session list is None, so the
    # contract answers unknown rather than calling every owner dead.
    claim_states = await steps.run(
        "classify_claims",
        active_issue_claims.classify_claims,
        active_issues["rows"],
        live_session_ids=(
            board._live_launcher_session_ids(live) if live_error is None else None
        ),
        fleet_config_dir=Path(cfg.fleet_config_dir),
    )
    # Per-card transcript reads — unbounded in session count and re-run every
    # 5s while the Board is open, so it goes off the loop like the five
    # inputs above.
    session_cards = await steps.run(
        "merge_sessions",
        board.merge_sessions,
        live, state["rows"],
        active_issue_repos=board.active_issue_repos(active_issues["rows"], claim_states),
        lane_issues=card_summary.lane_issues(active_issues["rows"], claim_states),
    )
    # A permission prompt is answered from the Board only on the owner's own
    # sessions and channel sessions: chief lanes and the chief lose the card.
    managed = await steps.run("read_chief_managed", managed_sids, Path(cfg.chief_managed_file))
    owner_sessions.keep_owner_permission_cards(session_cards, managed)
    await steps.run("lane_steer", lane_steer.annotate_board, session_cards, managed, state["rows"])
    # The drawer's Rename opens the same Rename / link dialog as the Coding
    # tab, which reads ``web_url`` — without this it said "Not available yet"
    # for a live Claude PTY session the Coding tab linked fine. Same
    # bounded transcript scan, off the loop and memoized in _helpers, so the
    # Board poll re-uses whatever the (identically-paced) sessions poll found.
    await steps.run("attach_provider_web_urls", attach_provider_web_urls, session_cards, cfg)
    sent_answers = await steps.run(
        "recheck_chief_sends", board_owner.recheck_chief_sends, live, state["rows"], sent_answers)
    ci_snap = ci_runs.snapshot()
    columns = board.build_board(session_cards, github, job_cards + ci_runs.board_cards(ci_snap))
    columns["done"] = await steps.run(
        "annotate_proof", proof_judge.annotate, columns["done"], cfg.projects_dir)
    active_issue_claims.mark_active_backlog(columns, active_issues["rows"], claim_states)
    bucket_sources = await steps.run(
        "read_plan_index", _read_bucket_sources,
        Path(cfg.chief_plan_file), active_issues_file, cfg.fleet_config_dir)
    buckets, owner_section = _place_backlog(
        columns, github, bucket_sources, active_issues["available"])
    digest = await steps.run(
        "morning_digest", morning_digest.build,
        Path(cfg.chief_plan_file), columns["other"], cfg.github_owner)

    return {
        "generated_at": datetime.now(timezone.utc)
        .isoformat(timespec="seconds")
        .replace("+00:00", "Z"),
        "columns": columns,
        "github": _github_section(github),
        # Red CI per fleet repo; ``available: false`` means CI is unknown, not green.
        "ci": ci_runs.section(ci_snap),
        **_source_sections(live_error, state, active_issues),
        # Age of the jobs runtime snapshot the job cards came from,
        # so a stale one can never pass for current.
        "jobs_snapshot": jobs_snapshot.latest_description(),
        # Where each backlog issue stands: the per-bucket counts every card
        # reads, and the sources the buckets could not read, so the client
        # says "unknown" instead of "Not planned".
        "backlog_buckets": buckets,
        # Issues waiting on the owner (owner_check labels), from their own
        # cache: ``available: false`` until a list has landed, never "none".
        # Each item carries its backlog ``bucket`` and whether it is ``counted``.
        "owner_checks": owner_section,
        # The sent answers' rows, from their file, so every device shows the same.
        "answer_jobs": sent_answers,
        "digest": digest,
    }


def _source_sections(
    live_error: Optional[str], state: Dict[str, Any], active_issues: Dict[str, Any],
) -> Dict[str, Any]:
    """Whether each card source could be read, and how fresh it is.

    ``live_sessions.available: false``: Claude's turn and Your turn are unknown, not empty.
    """
    return {
        "live_sessions": {"available": live_error is None, "error": live_error},
        "sessions_state": {
            "available": state["available"], "stale": state["stale"], "updated_at": state["updated_at"],
        },
        "active_issues": {
            "available": active_issues["available"],
            "updated_at": active_issues["updated_at"],
            "count": len(active_issues["rows"]),
        },
    }


def _place_backlog(
    columns: Dict[str, Any],
    github: Dict[str, Any],
    sources: Tuple[Dict[str, Any], bool, Optional[set]],
    markers_available: bool,
) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """Put every open issue in one bucket; return that section and the owner checks.

    The records join the Backlog list here. Your turn's owner count reads the
    same partition: an open owner check counts only while its issue sits in
    Waiting on you. Before the first GitHub fetch there is no partition, so
    the owner items keep the plain unmarked rule.
    """
    plan_index, markers_missing, dormant_repos = sources
    records = [dict(row) for row in github.get("records") or []]
    buckets = backlog_buckets.classify(
        columns["backlog"], records, plan_index,
        markers_read=markers_available or markers_missing,
        dormant_repos=dormant_repos,
    )
    columns["backlog"] = columns["backlog"] + records
    owner_section = owner_checks.snapshot()
    if github.get("fetched_at") is not None:
        buckets["your_turn"] = backlog_buckets.owner_counts(
            columns["backlog"], owner_section["items"], plan_index)
        if owner_section["available"]:
            owner_checks.set_uncounted(
                item["ref"] for item in owner_section["items"]
                if not item["counted"] and not item.get("mark"))
    return buckets, owner_section


def _read_bucket_sources(
    plan_file: Path, markers_file: Path, fleet_config_dir: str,
) -> Tuple[Dict[str, Any], bool, Optional[set]]:
    """The plan index, whether the marker file is simply absent, and the dormant repos.

    An absent marker file means no issue is claimed, a known answer; a file
    that is there but unreadable leaves every claim unknown. The dormant
    repos are ``None`` when the fleet scope could not be read.
    """
    scope = fleet_scope.list_repos(fleet_config_dir)
    dormant = (
        {str(r["name"]).lower() for r in scope["repos"] if r["status"] == fleet_scope.DORMANT}
        if scope["available"] else None
    )
    return chief_plan.read_plan_index(plan_file), not markers_file.exists(), dormant


@router.get("/api/board/chief-plan")
async def get_chief_plan(request: Request) -> Dict[str, Any]:
    """The chief's plan for the Board's "Chief's plan" card.

    Read-only, polled alongside ``/api/board``: ``state`` is ``ok`` (with
    ``updated_at``, ``lanes``, ``queue``, ``waiting_on_roberto``), ``empty``
    or ``unreadable``. Whether the chief is running is the client's to say,
    from the session cards ``/api/board`` already carries.

    An ``ok`` plan also carries ``answered``: the keys of the
    questions any device already answered on this version of the plan, so
    every device marks them alike.
    """
    cfg: WebappConfig = request.app.state.webapp_config
    return await run_on(BOARD_FILES, _read_plan_with_answers, cfg)


def _read_plan_with_answers(cfg: WebappConfig) -> Dict[str, Any]:
    return chief_answers.read_plan_with_answers(Path(cfg.chief_plan_file), cfg.github_owner)


@router.post("/api/board/chief-plan/prune")
async def post_chief_plan_prune(request: Request) -> Dict[str, Any]:
    """Clear every ``merged`` row from the chief's plan (Tailscale + passkey).

    The edit is fleet-config's own plan writer; the app never writes the file.
    ``{"pruned": n}`` on success. 503 when fleet-config cannot serve the verb
    (the plan file is untouched), 409 when the writer refuses the plan on disk.
    """
    cfg: WebappConfig = request.app.state.webapp_config
    try:
        pruned = await run_on(OUTBOUND, plan_prune.prune_merged, cfg.fleet_config_dir, cfg.chief_plan_file)
    except plan_prune.PlanPruneUnavailable as exc:
        raise HTTPException(status_code=503, detail=redact(exc))
    except plan_prune.PlanPruneRefused as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    return {"pruned": pruned}


@router.post("/api/board/chief/answered")
async def post_chief_answered(request: Request) -> Dict[str, Any]:
    """Record the questions the answer sheet just sent (Tailscale +
    passkey, as every ``/api/board/chief/`` route).

    Body: ``{"updated_at": <the plan version answered>, "ids": [<key>]}``.
    Recorded only while that is still the plan on disk; a plan the chief has
    since rewritten has no use for the marks, so ``recorded`` is ``false``
    and nothing is written. Either way the reply carries the current plan's
    ``updated_at`` and ``answered`` keys. Never touches the plan file.
    """
    body = await maybe_json(request)
    updated_at = body.get("updated_at")
    ids = chief_answers.clean_ids(body.get("ids"))
    if not isinstance(updated_at, str) or ids is None:
        raise HTTPException(
            status_code=400, detail="updated_at must be a string and ids a list of strings"
        )
    cfg: WebappConfig = request.app.state.webapp_config
    plan = await run_on(BOARD_FILES, _read_plan_with_answers, cfg)
    if plan["state"] != "ok":
        return {"recorded": False, "updated_at": "", "answered": []}
    if plan["updated_at"] != updated_at:
        return {"recorded": False, "updated_at": plan["updated_at"], "answered": plan["answered"]}
    try:
        answered = await run_on(BOARD_FILES, chief_answers.record_answered, updated_at, ids)
    except OSError as exc:
        logger.warning("⚠️ chief answered marks not written: %s", exc)
        raise HTTPException(status_code=500, detail="answered marks not written")
    return {"recorded": True, "updated_at": updated_at, "answered": answered}


@router.get("/api/rate-limits")
async def get_rate_limits(request: Request) -> Dict[str, Any]:
    """The quota rows behind both tabs' usage meters.

    The one quota endpoint: the Coding tab's full meter and the Board's
    compact one both render from the client's single poll of this route,
    which runs whatever tab is up, so neither depends on the other having
    been opened and the two can never disagree. ``GET /api/board`` carries
    no quota of its own.

    Both heavy agents are always returned, in a fixed order; the row
    set does not depend on the caller's selected model. Grok's row is
    added only while the meter shows Grok, since reading its ledger spawns
    the Grok CLI. Antigravity's row is always returned (the chief reads it
    whether or not the card shows it); its CLI runs on a background thread
    at most every few minutes.
    """
    cfg: WebappConfig = request.app.state.webapp_config
    # A copy: the snapshot is shared across polls and Grok's row is appended.
    snapshot, _age = await rate_limits_cache(request.app).get()
    quota_lines = list(snapshot)
    _refresh_codex_for_lines(cfg, quota_lines)
    if "grok" in cfg.usage_providers:
        quota_lines.append(quota_usage.grok_quota_line())
    quota_lines.append(antigravity_quota.antigravity_quota_line())
    return {"quota_lines": quota_lines}


@router.post("/api/board/github/refresh")
async def refresh_github(request: Request) -> Dict[str, Any]:
    """Run the fleet-wide gh searches now: the ↻ tap, which always runs.

    The owner-check list, the CI sweep and the proof judge then start in
    background threads (:func:`view_refresh.start_after_search`), so the ↻
    never waits on them and they are not one burst with the searches; the poll
    shows them landing. The open Board's own refresh is server-side, started
    from its poll (see :func:`get_board`).
    """
    cfg: WebappConfig = request.app.state.webapp_config
    snap = await run_on(OUTBOUND, github_client.refresh, cfg.github_owner)
    view_refresh.start_after_search(cfg, snap)
    return _github_section(snap)


# GitHub's own title limit is 256; the body cap keeps a filed issue a work
# request, well under GitHub's 65,536, rather than a document dump.
_FILE_TITLE_MAX = 256
_FILE_BODY_MAX = 20_000
# Appended server-side, so a delegate-filed issue always says where it came from.
_DELEGATE_FOOTER = (
    "\n\n---\nFiled through the launcher's delegate token. The fleet chief "
    "triages it before any lane builds it."
)


@router.post("/api/board/issues/file")
async def file_issue(request: Request) -> Dict[str, Any]:
    """File a GitHub issue for the chief to triage, without spawning anything.

    Body: ``{"repo": str, "title": str, "body": str, "proof"?: {"pr": int,
    "issue": int}}``. The repo must be one in the projects folder, the same
    lookup ``issues/start`` uses. This is the one write the delegate token may
    make (:mod:`src.auth.delegate_token`); an issue it files carries a footer
    saying so.

    ``proof`` names the Done row whose doubt this fix answers: see
    :func:`board_owner.proof_source` and :func:`board_owner.answer_doubt_with_fix`.
    A failed filing changes nothing, so the doubt stays open.
    """
    cfg: WebappConfig = request.app.state.webapp_config
    body = await maybe_json(request)
    title = str(body.get("title") or "").strip()
    text = str(body.get("body") or "").strip()
    delegate = bool(getattr(request.state, "delegate", False))
    proof = board_owner.proof_source(body.get("proof"), delegate)
    title_max = board_owner.FIX_TITLE_MAX if proof else _FILE_TITLE_MAX
    if not title:
        raise HTTPException(status_code=400, detail="title is required")
    if len(title) > title_max:
        raise HTTPException(status_code=400, detail=f"title is over {title_max} characters")
    if len(text) > _FILE_BODY_MAX:
        raise HTTPException(status_code=400, detail=f"body is over {_FILE_BODY_MAX} characters")
    entry = _resolve_repo_entry(cfg, str(body.get("repo") or "").strip())
    if delegate:
        text += _DELEGATE_FOOTER
    try:
        url = await run_on(OUTBOUND,
            github_client.create_issue, cfg.github_owner, entry.name, title, text,
            board_owner.FIX_LABELS if proof else (),
        )
    except github_client.GhError as exc:
        logger.warning(f"⚠️ filing an issue on {entry.name} failed: {exc}")
        raise HTTPException(status_code=502, detail=f"gh could not file the issue: {redact(exc)}")
    logger.info(f"✅ issue filed on {entry.name}{' by the delegate token' if delegate else ''}: {url}")
    if not proof:
        return {"repo": entry.name, "url": url}
    answered = await run_on(BOARD_FILES,
        board_owner.answer_doubt_with_fix, cfg, entry.name, proof, url, title)
    return {"repo": entry.name, "url": url, **answered}


@router.get("/api/board/sessions/{sid}/exchange")
async def session_exchange(sid: str, request: Request) -> Dict[str, Any]:
    """Last user↔assistant exchange for a live session (Tailscale + passkey).

    Structured Claude/Codex history wins when it correlates safely. A Claude
    session whose state row names no transcript — the rowless window a
    ``/resume`` or ``/clear`` opens — has its conversation
    correlated from the filesystem instead, reported as ``native_scan``
    because that match is inferred rather than exact. An unsupported agent,
    or a scan that refuses, falls back to the launcher's exact-id PTY
    capture + input audit, parsed on demand (never on the Board poll).
    Distinct unavailable reasons let the client separate true-empty from
    source error.

    A consulted scan also reports ``title_check``: the PTY window
    title can *disprove* a scanned conversation — refusing it in favour of
    the capture when the two name different conversations — and says
    ``unknown`` when it cannot settle the question rather than passing for
    agreement. See ``transcript_locate._disprove_by_live_title``.

    Built through a per-session :class:`app.webapp.hot_poll.HotPoll`:
    past its deadline the answer is the last good one, with
    ``stale: true`` and ``age_seconds``.
    """
    cfg: WebappConfig = request.app.state.webapp_config
    poll = session_poll(request.app.state, "GET exchange", sid)
    return await poll.get(functools.partial(_build_exchange, cfg, sid))


async def _build_exchange(cfg: WebappConfig, sid: str, steps: BuildSteps) -> Dict[str, Any]:
    (live, host_error), state = await asyncio.gather(
        steps.run("read_live_sessions", read_live_sessions, cfg.session_host_port),
        steps.run("read_sessions_state", board.read_sessions_state, Path(cfg.sessions_state_file)),
    )
    session = next(
        (item for item in live if str(item.get("session_id")) == str(sid)), None
    )
    if session is None:
        # An unreadable session list is not "the session ended": the
        # session may be alive behind a session-host that timed out once.
        return unavailable(
            SESSION_HOST_UNREACHABLE if host_error else "session_not_found"
        )
    row = board.state_row_for_session(live, state["rows"], sid)
    transcript = (row or {}).get("transcript_path")
    result = await steps.run(
        "resolve_exchange",
        resolve_exchange,
        session,
        transcript,
        audit.transcript_path(sid),
        audit.session_log_path(sid),
        live,
    )
    if result.get("source") == "native_scan":
        # The row named no transcript and the conversation was correlated
        # from the filesystem instead — an inferred match, so it
        # leaves its own breadcrumb rather than passing for an exact one.
        logger.info(
            "ℹ️ Board exchange %s (%s) used a scanned native transcript; "
            "no state row named one",
            sid[:8], session.get("agent") or "claude",
        )
    elif result.get("source") == "launcher":
        logger.info(
            "ℹ️ Board exchange %s (%s) used exact-id launcher capture; "
            "native transcript unavailable",
            sid[:8], session.get("agent") or "claude",
        )
    elif not result.get("available"):
        logger.info(
            "ℹ️ Board exchange %s (%s) unavailable: %s",
            sid[:8], session.get("agent") or "claude", result.get("reason"),
        )
    return result


def _opens_pc_window(chief_dispatch: bool, body: Dict[str, Any]) -> bool:
    """Whether a Board launch may open the PC mirror window.

    The fleet chief dispatches over loopback with no browser flag, and its
    workers run unwatched: a window per dispatch put its whole queue on
    The owner's desktop. Such a launch opens none; the window comes when he
    opens the session himself (the Code tab's row, or the mirror action).
    A browser's own Board tap (``desktop`` or ``in_page`` set) keeps the
    usual rule, chief running or not.
    """
    return not chief_dispatch or bool(body.get("desktop")) or bool(body.get("in_page"))


def _dispatch_session_name(repo: str, number: int, title: str) -> str:
    """``<repo>#<N> <issue title>`` for a chief-dispatched session.

    ``title`` is the request's own when it carries one, else the Board's
    cached GitHub issue (a pure memory read). Neither known -> ``<repo>#<N>``
    alone, never a guess. The session-host caps a manual title at its own
    length limit, after the ``<repo>#<N>`` prefix that identifies the work.
    """
    if not title:
        title = next(
            (
                str(row.get("title") or "").strip()
                for row in github_client.snapshot().get("issues") or []
                if row.get("number") == number
                and str(row.get("repo") or "").lower() == repo.lower()
            ),
            "",
        )
    return f"{repo}#{number} {title}".strip()


@router.post("/api/board/issues/start")
async def start_issue(request: Request) -> Dict[str, Any]:
    """One-tap ▶ Start / ⚡ YOLO on a backlog card (Tailscale + passkey).

    Body: ``{"repo": str, "number": int, "mode": "start"|"yolo",
    "model": str, "rows": int, "cols": int, "title": str}``. The repo must
    resolve to a directory in the projects folder (the same live listing the
    Coding tab launches from); the prompt is built here as
    ``/issue-<mode> <number>`` — client text never reaches the command line.
    Spawns a streamed PTY session exactly like a Coding-tab launch (PC
    mirror rules included); the `/issue-*` skills themselves handle branch +
    worktree claiming inside the session.

    ``model`` is the dispatch bar's provider-qualified selector
    applied to one-tap starts. Absent (stale-cache
    client) → the persisted Coding model.

    The optional ``title`` (the Board card's issue title) auto-names the
    session after the issue via the manual-override path, so it is
    recognizable in the Coding tab without waiting for the agent to self-name.
    The title is display data — it never reaches the command line.

    The optional ``brief`` is a dispatcher's scope,
    queue and constraints for the lane, carried on the one channel the lane
    trusts — its launch command. The text is written to a launcher-owned file
    (:mod:`src.chief.lanes.dispatch_brief`) and only that uuid-named path is appended as
    ``--brief <path>``, so the invariant above still holds. Absent (or
    ``null``) → the prompt is byte-identical to a brief-less start; empty or
    oversize → 400.
    A ``playbook`` id pre-fills the brief from that playbook
    (:mod:`src.chief.lanes.playbooks`); a ``brief`` beside it is the owner's edit and wins.

    The optional ``effort`` overrides the saved per-model effort for this
    launch (:func:`_launch_flags`); the response echoes it only when applied.
    """
    cfg: WebappConfig = request.app.state.webapp_config
    body = await maybe_json(request)
    repo = str(body.get("repo") or "").strip()
    mode = str(body.get("mode") or "start").strip().lower()
    if mode not in ("start", "yolo"):
        raise HTTPException(status_code=400, detail=f"unknown mode: {mode}")
    number = _issue_number(body)
    rows = safe_int(body, "rows", 40)
    cols = safe_int(body, "cols", 120)
    title = str(body.get("title") or "").strip()
    model = str(body.get("model") or "").strip().lower()
    brief, playbook_id = await board_playbooks.resolve_brief(body)
    entry = _resolve_repo_entry(cfg, repo)
    switch = await _auto_switch(cfg, model, Path(entry.project_dir))
    await refresh_agy_catalog(model)
    agent, base_flags, effort = _launch_flags(cfg, body, model, switch)

    prompt = f"/issue-{mode} {number}"
    brief_path = None
    if brief is not None:
        brief_path = await run_on(BOARD_FILES, dispatch_brief.write_brief, brief)
        prompt = f"{prompt} --brief {brief_path.as_posix()}"
    native_name_flags = agents.native_session_name_flags_for(agent, title)
    flags = " ".join(
        part for part in (base_flags, native_name_flags, prompt_argument(agent, prompt)) if part
    )
    try:
        session, sid = await spawn_launcher_session(
            spawn_claude_session, cfg,
            project_dir=Path(entry.project_dir), name=entry.name,
            flags=flags, agent=agent, rows=rows, cols=cols,
        )
        await type_launch_line(cfg.session_host_port, sid, agent, prompt)
    except Exception:
        # No lane will ever read it — don't leave it for the TTL sweep.
        if brief_path is not None:
            await run_on(BOARD_FILES, dispatch_brief.discard_brief, brief_path)
        raise
    if brief is not None:
        await run_on(BOARD_FILES, board_playbooks.remember_brief, entry.name, number, brief, playbook_id)
    chief_dispatch = await board_chief._mark_chief_managed(
        cfg, request, sid, entry.name, number)
    await audit_session_start_and_maybe_mirror(
        cfg, request, body,
        sid=sid, agent=agent, name=entry.name, project=entry.project_dir,
        skill=prompt, audit_mod=audit, mirror_fn=open_local_terminal_window,
        brief_chars=len(brief) if brief is not None else None,
        mirror=_opens_pc_window(chief_dispatch, body), chief_dispatch=chief_dispatch,
    )
    await _name_launched_session(cfg, sid, entry.name, number, title, chief_dispatch, switch)
    applied = applied_effort(agent, base_flags, effort)
    return {"launched": prompt, "repo": entry.name, "session": session,
            "auto_switch": switch.payload(model), **({"effort": applied} if applied else {})}


async def _name_launched_session(
    cfg: WebappConfig, sid: Optional[str], repo_name: str, number: int, title: str,
    chief_dispatch: bool, switch: auto_switch.SwitchDecision,
) -> None:
    # Auto-name the session after the issue title: a Board-started
    # session is then recognizable in the Coding tab immediately, instead of
    # inheriting the first-prompt/OSC-derived default. Reuses the manual
    # override (a launcher-side ``manual_title`` set, wins over the agent's
    # later self-naming). Best-effort — a rename failure must never fail an
    # otherwise-successful launch. No readiness wait needed: the rename is a
    # pure in-memory attribute set on the session record, never typed into
    # the PTY (the racy agent-native injection was since removed). Agents
    # with a verified spawn-time --name flag also receive the same safe title
    # above, so their native resume picker is synchronized from birth.
    # A chief dispatch types only the launch command, so the first-prompt
    # capture would name the lane after that command and its brief path.
    # It is named `<repo>#<N> <issue title>` instead, through the same
    # rename; the host keeps `manual_title` apart from the captured prompt
    # title, so the name survives the capture. Manual starts keep `title`.
    name = _dispatch_session_name(repo_name, number, title) if chief_dispatch else title
    if switch.outcome == "switched":
        name = f"{name or repo_name} · Grok fallback"
    if sid and name:
        await _auto_name_session(cfg, sid, name)


def _launch_flags(
    cfg: WebappConfig, body: Dict[str, Any], model: str, switch: auto_switch.SwitchDecision
) -> Tuple[str, str, Optional[str]]:
    """``(agent, flags, effort)`` for an issue start.

    ``effort`` is the body's per-launch override of the saved per-model
    effort: one the requested model does not offer is a 400 naming the
    allowed ones, and ``None`` (absent) builds the command from the saved effort.
    """
    effort = dispatch_effort(
        requested_effort(body), model or cfg.claude_model, switch.model or cfg.claude_model)
    if switch.model:
        return (*_agent_and_flags(cfg, switch.model, effort), effort)
    return "claude", build_claude_flags(cfg, effort_override=effort), effort


async def _auto_switch(
    cfg: WebappConfig, model: str, project_dir: Path
) -> auto_switch.SwitchDecision:
    """Whether this dispatch's Sonnet lane runs on Grok; see :mod:`src.usage.auto_switch`.

    The quota read, the install probe and the trust read are skipped unless
    the rule can apply, so a toggle-off start costs nothing extra.
    """
    if not cfg.grok_auto_switch or model not in auto_switch.SONNET_DISPATCH_MODELS:
        return auto_switch.SwitchDecision(model)
    lines = await run_on(BOARD_FILES, read_quota_lines, cfg)
    claude = next((line for line in lines if line.get("harness") == "claude"), None)
    decision = auto_switch.decide(
        model, enabled=True, claude_line=claude, now=time.time(),
        grok_installed=await run_on(BOARD_FILES, agents.is_installed, "grok"),
        repo_trusted=await run_on(BOARD_FILES,
            auto_switch.grok_trusts, project_dir, quota_usage.grok_home()),
    )
    logger.info(
        "ℹ️ Grok auto-switch for %s: %s (%s), Claude weekly %s%% vs pace %s%%",
        project_dir.name, decision.outcome, decision.reason,
        decision.weekly_pct, decision.pace_pct,
    )
    return decision


def _issue_number(body: Dict[str, Any]) -> int:
    """The body's positive issue ``number``; 400 otherwise."""
    try:
        number = int(body.get("number"))
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail="number must be an integer")
    if number <= 0:
        raise HTTPException(status_code=400, detail="number must be positive")
    return number


async def _auto_name_session(cfg: WebappConfig, sid: str, name: str) -> None:
    """Rename a just-started session; a failure is logged, never raised."""
    try:
        await run_on(SESSION_HOST,
            session_client.rename, cfg.session_host_port, sid, name
        )
    except session_client.SessionHostError as exc:
        logger.warning(
            "⚠️ Board issue-start could not auto-name session %s: %s",
            sid[:8], exc,
        )

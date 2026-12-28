"""Session-claim/merge logic for the Board tab (split out of ``board.py``).

Joins the **live session list** from the session-host
(``session_client.list_sessions``) with the hook-written state rows
(:mod:`src.board.live.state`) into board cards. The join is exact launcher id +
agent when a writer supplies those fields; legacy Claude rows fall back to an
agent-gated normalized-cwd claim. Two legacy live sessions in one directory
tie-break by most recent ``started_at``; the rest show ``unknown``.

Shared session title: the state row also carries ``name``/``name_source``
(the live Claude Code session title). :func:`merge_sessions`
copies those onto every card as ``shared_name``/``shared_name_source``, and
:func:`attach_shared_names` runs the identical agent-aware claim walk for the
Coding tab's own ``/api/claude-code/sessions`` list — so a live session
resolves to the same state row, and therefore the same title, on both tabs.
"""

from __future__ import annotations

import logging
import os
import re
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import AbstractSet, Any, Callable, Dict, FrozenSet, List, Optional, Tuple

from src import audit
from src._log_once import log_once
from src.board.cards import card_status, card_summary
from src.board.live import pty_status
from src.board.live.active_issue_claims import CLAIM_DEAD
from src.board.live.pending_decision import pending_decision_in
from src.board.live.state import STATE_STALE_AFTER, age_seconds, parse_iso, utc_now
from src.board.live.transcript import (
    ExchangeTail,
    _external_row_liveness,
    _last_activity,
    _refine_waiting_status,
    _transcript_overlay,
    last_transcript_model,
    lift_agy_question,
)
from src.session_model import on_neon, session_model_label
from src.session_view.screen import permission_prompt, plan_picker

logger = logging.getLogger(__name__)

# Worktree sibling suffix (``skills/_lib/worktree_claim.py``'s ``<repo>-wt-<N>``)
# stripped so a session built in an isolated worktree still resolves to its
# primary repo's own active-issue marker.
_WORKTREE_SUFFIX_RE = re.compile(r"-wt-\d+$")


def _normalize_repo_name(name: str) -> str:
    """Lower-cased repo key for a project/directory name, worktree-suffix
    stripped — see :data:`_WORKTREE_SUFFIX_RE`."""
    return _WORKTREE_SUFFIX_RE.sub("", str(name or "").strip().lower())


def active_issue_repos(
    active_issue_rows: Dict[str, Any],
    claim_states: Optional[Dict[str, str]] = None,
) -> FrozenSet[str]:
    """Distinct lower-cased repo names carrying a live active-issue marker.

    :func:`src.board.live.state.read_active_issues` already prunes stale/malformed
    rows, so every ``repo`` value seen here is a currently-open issue
    workflow — unless ``claim_states`` (keyed like the rows, see
    :func:`src.board.live.active_issue_claims.classify_claims`) positively marks a row
    ``dead``, whose lane is gone and so no longer holds its repo's sessions
    out of ``idle-finished``. ``unknown`` keeps the row, as before.
    This is the cheap, already-fetched-every-poll signal
    :func:`merge_sessions` uses to keep a session's card out of
    ``idle-finished`` while its own repo's issue work is still open —
    coarser than the branch/PR-level evidence the issue itself describes
    (that would need a new ``git``/``gh`` call per session per poll, which
    this Board explicitly never does — see ``scanner.git_status``'s own
    on-demand-only docstring), but free and directionally right: prefer
    under-claiming ``idle-finished`` over asserting it from mere silence.
    """
    states = claim_states or {}
    repos = set()
    for key, row in active_issue_rows.items():
        if states.get(key) == CLAIM_DEAD:
            continue
        if isinstance(row, dict):
            repo = row.get("repo")
            if isinstance(repo, str) and repo.strip():
                repos.add(repo.strip().lower())
    return frozenset(repos)

_EPOCH = datetime.min.replace(tzinfo=timezone.utc)

# One breadcrumb per rejected state id per webapp process. GET /api/board polls
# every five seconds; logging every rejection on every poll would bury the
# useful diagnosis in noise. Bound the set so a very long-lived tray cannot
# accumulate ids without limit.
_LOGGED_SUPPRESSED_ROWS: set[str] = set()
_SUPPRESSED_LOG_CAP = 512

# Plan picker on screen. Claude Code can keep the pending
# ``ExitPlanMode`` call off disk while its picker is up (measured at 31 s;
# a later probe saw it still missing 90 s in), so the transcript tail reads
# as "nothing pending" and the card lands in ``idle-finished`` /
# ``awaiting-input``. The hook side is reliable: in both a plan-mode and a
# skip-permissions session the picker fires a ``permission_prompt``
# Notification ~6 s after it appears, which stamps ``needs-you``. So only the
# outcomes of a ``needs-you`` split that found no pending decision
# (:data:`src.board.cards.card_status.SCREEN_CHECKED`) get the screen check — the
# same read Chat's plan card does (``src.session_view.screen.plan_picker``).

# A permission prompt on screen. The transcript can't tell a tool call
# waiting on the owner's Allow from one still running (both are a pending
# ``tool_use``), so the same screen read also looks for Claude Code's
# permission prompt (``src.session_view.screen.permission_prompt``); one up makes
# the card ``awaiting-decision`` with ``decision: "permission"``.

# session id -> ((capture size, mtime_ns, rows, cols), (plan picker showing,
# permission prompt or None)). The render is the cost (~55 ms for the 96 KB tail on the dev box, per card), and
# a session sitting on a picker or at its prompt doesn't write to its capture
# (probed: no change in 40 s and 60 s), so an unchanged file is answered from
# this and a card renders once per change, not once per 5 s poll. Pruned to
# the live list on each merge.
_ScreenPickers = Tuple[bool, Optional[Dict[str, Any]]]
_PICKER_SCREEN_CACHE: Dict[str, Tuple[Tuple[int, int, int, int], _ScreenPickers]] = {}
_NO_PICKERS: _ScreenPickers = (False, None)

# A card's ``decision`` by the pending tool it waits on (``_decision_kind``):
# the Board answers a plan from its own card; a question is answered in Chat.
_DECISION_KINDS = {"ExitPlanMode": "plan", "AskUserQuestion": "question", "ask_question": "question"}


def _screen_pickers(sess: Dict[str, Any]) -> _ScreenPickers:
    """``(plan picker showing, permission prompt)`` on a live launcher PTY
    running Claude, from one cached render of its screen.

    Nothing (``(False, None)``) whenever it can't be read — a detached
    (``remote``) session has no screen here, a dead one's last frame proves
    nothing, and an unreadable capture is no picker — so the caller keeps its
    transcript answer and this check never forces one.
    """
    sid = str(sess.get("session_id") or "")
    if (
        not sid
        or sess.get("kind") != "pty"
        or str(sess.get("agent") or "claude").lower() != "claude"
        or not sess.get("alive", True)
    ):
        return _NO_PICKERS
    path = audit.transcript_path(sid)
    rows = int(sess.get("rows") or 40)
    cols = int(sess.get("cols") or 120)
    try:
        st = os.stat(path)
    except OSError:
        return _NO_PICKERS
    key = (st.st_size, st.st_mtime_ns, rows, cols)
    cached = _PICKER_SCREEN_CACHE.get(sid)
    if cached is not None and cached[0] == key:
        return cached[1]
    text = plan_picker.read_capture_tail(path)
    if text is None:
        return _NO_PICKERS
    lines = plan_picker.screen_lines(text, rows, cols)
    plan = plan_picker.parse_picker(lines) is not None
    prompt = None if plan else permission_prompt.parse_permission_prompt(lines)
    before = cached[1] if cached is not None else _NO_PICKERS
    if plan != before[0]:
        logger.info(
            "ℹ️ Board: plan picker %s on screen for %s",
            "showing" if plan else "no longer", sid[:8],
        )
    if (prompt is None) != (before[1] is None):
        logger.info(
            "ℹ️ Board: permission prompt %s on screen for %s%s",
            "showing" if prompt else "no longer", sid[:8],
            "" if prompt is None else (" (recognised)" if prompt["recognised"] else " (not recognised)"),
        )
    _PICKER_SCREEN_CACHE[sid] = (key, (plan, prompt))
    return plan, prompt


def _plan_picker_on_screen(sess: Dict[str, Any]) -> bool:
    """Whether a live launcher PTY running Claude shows the plan picker now."""
    return _screen_pickers(sess)[0]


def _permission_prompt_on_screen(sess: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """The permission prompt a live launcher PTY running Claude shows now, as
    :func:`src.session_view.screen.permission_prompt.parse_permission_prompt` reads
    it, or ``None``."""
    return _screen_pickers(sess)[1]


def _normalize_dir(raw: Any) -> str:
    """Forward slashes, lowercase, no trailing slash — the hook-side rule."""
    return str(raw or "").replace("\\", "/").rstrip("/").lower()


def _row_agent(row: Dict[str, Any]) -> str:
    """A state row with no ``agent`` is a Claude Code row by definition."""
    return str(row.get("agent") or "claude").strip().lower()


def _session_agent(session: Dict[str, Any]) -> str:
    return str(session.get("agent") or "claude").strip().lower()


def _cwd_agent_key(session: Dict[str, Any]) -> tuple:
    """(normalized project dir, agent) — the cwd fallback's matching grain."""
    return (_normalize_dir(session.get("project_dir")), _session_agent(session))


def _match_state_row(
    session: Dict[str, Any],
    unmatched: Dict[str, Dict[str, Any]],
    *,
    ambiguous_cwd: bool = False,
) -> Optional[str]:
    """Claim an agent-compatible state row for one live session.

    A writer-provided ``launcher_session_id`` is exact and wins first. Legacy
    Claude rows have neither that field nor ``agent`` and retain the normalized
    cwd fallback. Rows carrying a different launcher id are never allowed to
    fall back by cwd — that would reintroduce the same-session collision exact
    identity exists to prevent.

    The cwd fallback also requires the row's ``updated_at`` to be at-or-after
    the session's own ``started_at`` — a row genuinely written by this
    session can never predate the session's existence, so an older row can
    only be some other, unrelated conversation's leftover state in the same
    directory (e.g. a race where this session's own row hasn't landed yet).
    Without this guard the "most recently updated" tie-break could hand a
    brand-new session an hours-old sibling's title.

    ``ambiguous_cwd``: true when 2+ *live* sessions share this
    session's (cwd, agent) — set by :func:`_claim_walk` from the full live
    list, not just the rows still unclaimed. With only recency to go on, the
    cwd fallback has no way to tell which of several live siblings a given
    row actually belongs to; picking the highest-``updated_at`` one anyway
    cross-wires cards to the wrong session's transcript (reproduced live: 3
    concurrent sessions in one directory, all 3 assigned to each other's
    rows). Degrading to no match (``unknown`` card, no transcript) is safer
    than a confident wrong answer — same principle as the Codex ambiguity
    guard in :func:`src.session_view.reading.transcript_locate.find_codex_transcript`. Sessions that
    carry their own ``launcher_session_id`` (the exact-match path above)
    never reach here, so this only affects legacy/external sessions with no
    launcher id sharing a directory.
    """
    session_id = str(session.get("session_id") or "")
    agent = _session_agent(session)
    exact_sid: Optional[str] = None
    exact_stamp = _EPOCH
    for sid, row in unmatched.items():
        launcher_sid = str(row.get("launcher_session_id") or "")
        if launcher_sid and launcher_sid == session_id and _row_agent(row) == agent:
            stamp = parse_iso(row.get("updated_at")) or _EPOCH
            if exact_sid is None or stamp > exact_stamp:
                exact_sid, exact_stamp = sid, stamp
    if exact_sid is not None:
        return exact_sid

    if ambiguous_cwd:
        return None

    project_dir_norm = _normalize_dir(session.get("project_dir"))
    if not project_dir_norm:
        return None
    session_started = pty_status.session_started_at(session) or _EPOCH
    best_sid: Optional[str] = None
    best_stamp = _EPOCH
    for sid, row in unmatched.items():
        if _row_agent(row) != agent or row.get("launcher_session_id"):
            continue
        row_cwd = _normalize_dir(row.get("cwd"))
        if row_cwd != project_dir_norm and not row_cwd.startswith(project_dir_norm + "/"):
            continue
        stamp = parse_iso(row.get("updated_at")) or _EPOCH
        if stamp < session_started:
            continue
        if best_sid is None or stamp > best_stamp:
            best_sid, best_stamp = sid, stamp
    return best_sid


def _claim_walk(
    live: List[Dict[str, Any]], state_rows: Dict[str, Dict[str, Any]]
) -> tuple:
    """Assign state rows to live sessions, newest session first.

    The single source of the claim order — ``merge_sessions`` renders it and
    ``state_row_for_session`` resolves one session's row consistently with
    what the board displays. Returns ``(pairs, leftovers)`` where ``pairs``
    is ``[(session, row-or-None, sid-or-None), ...]`` (the
    ``state_sid`` — the claimed row's own key — rides alongside the row so
    ``merge_sessions`` can put it on the card) and ``leftovers`` the unclaimed
    rows.
    """
    unmatched = dict(state_rows)
    pairs: List[tuple] = []

    def started(sess: Dict[str, Any]) -> datetime:
        return pty_status.session_started_at(sess) or _EPOCH

    # Counted over the FULL live list (not the shrinking unmatched-rows
    # walk) — the ambiguity is about how many live sessions are competing
    # for this directory, independent of claim order.
    cwd_agent_counts = Counter(_cwd_agent_key(sess) for sess in live)

    for sess in sorted(live, key=started, reverse=True):
        ambiguous = cwd_agent_counts[_cwd_agent_key(sess)] > 1
        sid = _match_state_row(sess, unmatched, ambiguous_cwd=ambiguous)
        pairs.append((sess, unmatched.pop(sid) if sid else None, sid))
    return pairs, unmatched


def _claimed_transcript_paths(pairs: List[tuple]) -> "set[str]":
    """Transcript paths already backing a live, matched session's own row
    — an unmatched row pointing at the same file is a superseded
    leftover of that same session (re-keyed when a worker moved from one
    issue to the next), not independent evidence of a second live process."""
    claimed: "set[str]" = set()
    for sess, row, _sid in pairs:
        if not sess.get("alive") or not row:
            continue
        path = row.get("transcript_path")
        if path:
            claimed.add(path)
    return claimed


def _live_launcher_session_ids(live: List[Dict[str, Any]]) -> "set[str]":
    """Every currently-alive session-host id — the session-host is the
    authority on which PTYs it owns, so a hook row whose own
    ``launcher_session_id`` is absent from this set is provably dead, however
    recently its transcript happened to be touched."""
    return {
        str(sess.get("session_id"))
        for sess in live
        if sess.get("alive") and sess.get("session_id")
    }


def state_row_for_session(
    live: List[Dict[str, Any]],
    state_rows: Dict[str, Dict[str, Any]],
    session_id: str,
) -> Optional[Dict[str, Any]]:
    """The state row the board's merge assigns to this live session (or None).

    Used by the drill-down endpoint to find a session's
    ``transcript_path`` — the transcript UUID lives only in the hook row,
    never in the session-host record.
    """
    pairs, _ = _claim_walk(live, state_rows)
    for sess, row, _sid in pairs:
        if str(sess.get("session_id")) == str(session_id):
            return row
    return None


def state_sid_for_session(
    live: List[Dict[str, Any]],
    state_rows: Dict[str, Dict[str, Any]],
    session_id: str,
) -> Optional[str]:
    """The *conversation* id (the claimed row's own key) the board's merge
    assigns to this live session, or None — the sibling of
    :func:`state_row_for_session`, resolved through the identical claim walk
    so both answer about the same row.

    A live PTY's own id is the session-host's, not Claude Code's; the id
    ``claude --resume <id>`` needs is the state row's key. The chief resume
    lookup needs exactly that for the chief it is about to stop, so a
    chief nobody launched through ``ensure`` — whose row is therefore named
    after its project rather than ``"chief"`` — is still resumable back into
    itself.
    """
    pairs, _ = _claim_walk(live, state_rows)
    for sess, _row, sid in pairs:
        if str(sess.get("session_id")) == str(session_id):
            return sid
    return None


def attach_shared_names(
    live: List[Dict[str, Any]], state_rows: Dict[str, Dict[str, Any]]
) -> List[Dict[str, Any]]:
    """Join live session-host sessions with the state file's shared session
    title (``name``/``name_source``), for the Coding tab's
    Running-sessions list.

    Uses the exact same agent-aware :func:`_claim_walk` as :func:`merge_sessions`
    — both consumers must resolve a given live session to the same state row,
    or the Board tab and the Coding tab could show two different titles for
    the same session. Returns new dicts (each session's own fields plus
    ``shared_name``/``shared_name_source``, both ``None`` on no match) — the
    input dicts are never mutated.
    """
    pairs, _ = _claim_walk(live, state_rows)
    return [
        {
            **sess,
            "shared_name": (row or {}).get("name"),
            "shared_name_source": (row or {}).get("name_source"),
        }
        for sess, row, _sid in pairs
    ]


def attach_last_turn(
    live: List[Dict[str, Any]], state_rows: Dict[str, Dict[str, Any]]
) -> List[Dict[str, Any]]:
    """Each live session plus ``last_turn_at``: epoch seconds of the
    newest real conversation line (``user``/``assistant``) in its transcript,
    or ``None`` when that cannot be read.

    This is what "Last activity" means for a session nobody is typing into.
    The session-host's ``last_output_at`` is the PTY's last *paint*, so a
    footer refresh, a resize redraw or Claude Code's own periodic update
    check moves it for every session at once; it stays the host's measure for
    its steer and quiet-wait logic and is never a stand-in here. ``None`` is
    unknown, never "now": no state row, no transcript path, an unreadable
    file or no conversation line in the tail all land there.

    Same agent-aware claim walk as :func:`attach_shared_names`, so a session
    resolves to the same state row on every tab. Returns new dicts; the
    input is never mutated. Blocking file IO (one bounded tail read per
    session) - callers run it on a named pool.
    """
    pairs, _ = _claim_walk(live, state_rows)
    out: List[Dict[str, Any]] = []
    for sess, row, _sid in pairs:
        transcript = (row or {}).get("transcript_path")
        stamp = _last_activity(transcript) if transcript else None
        out.append({**sess, "last_turn_at": stamp.timestamp() if stamp else None})
    return out


def attach_transcript_model(
    live: List[Dict[str, Any]], state_rows: Dict[str, Dict[str, Any]]
) -> List[Dict[str, Any]]:
    """Each live session plus ``transcript_model`` (the live source of the
    chat header's model pill, which :func:`src.session_model.attach_models`
    reads): the model its Claude transcript last answered on or was last
    switched to in-session, whichever is newer.

    Same agent-aware claim walk as :func:`attach_shared_names`, so a session
    resolves to the same state row on every tab. ``None`` when there is no
    state row, no readable transcript or no assistant record yet. Returns new
    dicts; the input is never mutated. Blocking file IO (one bounded tail read
    per Claude session) - callers run it on a named pool. The Board
    cards keep the flag-only model: their lazy shared tail read is pinned to
    one per card, and the pill is the chat header's.
    """
    pairs, _ = _claim_walk(live, state_rows)
    out: List[Dict[str, Any]] = []
    for sess, row, _sid in pairs:
        transcript = (row or {}).get("transcript_path")
        is_claude = str(sess.get("agent") or "claude").lower() == "claude"
        model = last_transcript_model(transcript) if is_claude and transcript else None
        out.append({**sess, "transcript_model": model})
    return out


def merge_sessions(
    live: List[Dict[str, Any]],
    state_rows: Dict[str, Dict[str, Any]],
    *,
    now: Optional[datetime] = None,
    active_issue_repos: Optional[AbstractSet[str]] = None,
    lane_issues: Optional[Dict[str, str]] = None,
) -> List[Dict[str, Any]]:
    """Join live session-host sessions with hook state rows into board cards.

    Live sessions are walked newest-first. Exact launcher-session id + agent
    claims win; legacy Claude rows fall back to cwd recency. Later sessions in
    the same directory render ``unknown``. A state row with no live match only
    becomes an external card when recent transcript activity independently
    proves the process still exists — hook state alone is not liveness.
    Waiting statuses are checked against transcript activity — see
    :func:`src.board.live.transcript._transcript_overlay` — and a hook
    ``needs-you`` is then split into ``stalled`` / ``awaiting-decision`` /
    ``tool-pending`` / ``idle-finished`` / ``awaiting-input``
    by :func:`src.board.live.transcript._refine_waiting_status`, so a caller
    never has to fetch the exchange to tell those five apart. The raw
    ``needs-you`` string itself never reaches a card's ``status`` field.
    When that split finds no pending decision, a live launcher PTY running
    Claude gets one more check: the plan picker on its screen
    (:func:`_plan_picker_on_screen`, cached by the capture's size and mtime)
    makes it ``awaiting-decision`` — Claude can keep the ``ExitPlanMode``
    call off disk while the picker is up. Detached and state-only cards have
    no screen and keep the transcript's answer. The
    live session's ``last_output_at`` rides along with ``live_title`` to the
    matched-pairs call site only — a busy title with a genuinely
    stale PTY (no more raw output at all) falls through to this same
    transcript-based logic instead of being trusted blindly; unmatched rows
    have no live PTY to read a freshness stamp from, same scoping as
    ``live_title`` itself.

    ``idle-finished`` gets one more downgrade after that split: a
    clean stop with nothing pending is still only an *absence* of evidence,
    not positive proof the session's own work is done — a turn can end mid
    task (no tool call issued, nothing to structurally detect) just as
    cleanly as a turn that is genuinely finished. Per-session proof would
    need a fresh ``git``/``gh`` call this Board deliberately never makes on
    a poll, so ``active_issue_repos`` (see :func:`active_issue_repos`) is the
    cheap, already-fetched substitute: an ``idle-finished`` card whose repo
    still has an open issue workflow is reported ``awaiting-input`` instead
    — a coarser, repo-level check that can occasionally keep a genuinely
    finished session in view, which is exactly the asymmetry wanted here
    (under-claim, don't over-claim).

    Live-session cards also carry ``state_sid`` — the claimed state row's own
    key (``None`` when unmatched) — so a Slack ping's deep link, which only
    knows the hook's transcript UUID, can still resolve to the right card
    . State-only cards don't get one: they have no
    session-host id and no drawer target, so a deep link to one is out of scope.

    Blocking file IO (a transcript stat plus up to two bounded tail reads per
    waiting card — the activity window and one shared
    :class:`src.board.live.transcript.ExchangeTail` — and, for a screen-checked
    card, a capture stat plus a render when the capture changed) — callers run it
    on a named pool.
    """
    now = now or utc_now()
    active_repos = active_issue_repos or frozenset()
    cards: List[Dict[str, Any]] = []
    pairs, unmatched = _claim_walk(live, state_rows)
    # Two Board polls can merge at once (each on its own worker thread), so
    # the prune snapshots the keys and tolerates the other having got there.
    for gone in set(_PICKER_SCREEN_CACHE) - {str(s.get("session_id")) for s in live}:
        _PICKER_SCREEN_CACHE.pop(gone, None)

    issues = lane_issues or {}
    for sess, row, sid in pairs:
        cards.append(_live_card(sess, row, sid, now, active_repos, issues))
    card_summary.prune_to_rows(state_rows)

    claimed_transcripts = _claimed_transcript_paths(pairs)
    live_launcher_session_ids = _live_launcher_session_ids(live)

    for sid, row in unmatched.items():
        card = _external_card(
            sid, row, now, active_repos,
            claimed_transcripts=claimed_transcripts,
            live_launcher_session_ids=live_launcher_session_ids,
        )
        if card is not None:
            cards.append(card)

    return cards


def derive_card_status(
    row: Optional[Dict[str, Any]],
    anchor: Optional[datetime],
    *,
    now: datetime,
    project: Any,
    active_repos: AbstractSet[str],
    process_confirmed: bool = True,
    live_title: Optional[str] = None,
    last_output_at: Optional[float] = None,
    picker_on_screen: Optional[Callable[[], bool]] = None,
    tail: Optional[ExchangeTail] = None,
) -> Tuple[str, Optional[datetime]]:
    """A card's ``(status, age-anchor)`` from its claimed state row, if any.

    The one ordered derivation for live and external cards alike:

    1. a raw stamp outside :data:`src.board.cards.card_status.HOOK_STAMPS` is
       ``unknown``;
    2. :func:`src.board.live.transcript._transcript_overlay` overrides a waiting
       stamp from the live title and the transcript;
    3. :func:`src.board.live.transcript._refine_waiting_status` splits
       ``needs-you`` into a card value;
    4. ``picker_on_screen`` (a live launcher PTY only; ``None`` means no
       screen to read) turns a :data:`~src.board.cards.card_status.SCREEN_CHECKED`
       value into ``awaiting-decision``;
    5. ``idle-finished`` in a repo with an open issue workflow reads
       ``awaiting-input``: a clean stop is only an absence of evidence.

    An external card passes ``process_confirmed=False`` (no process evidence,
    so no ``stalled``) and no live title or screen. ``tail``, when given, is
    the row's transcript tail, so the caller can scan it again with no
    second read.
    """
    raw_status = (row or {}).get("status")
    status = raw_status if raw_status in card_status.HOOK_STAMPS else card_status.UNKNOWN
    if tail is None:
        tail = ExchangeTail((row or {}).get("transcript_path"))
    status, anchor = _transcript_overlay(
        row, status, anchor, now=now, live_title=live_title,
        last_output_at=last_output_at, tail=tail, process_confirmed=process_confirmed,
    )
    status = lift_agy_question(_refine_waiting_status(status, tail), tail, _row_agent(row or {}))
    if (
        picker_on_screen is not None
        and status in card_status.SCREEN_CHECKED
        and picker_on_screen()
    ):
        status = card_status.AWAITING_DECISION
    if status == card_status.IDLE_FINISHED and _normalize_repo_name(project) in active_repos:
        status = card_status.AWAITING_INPUT
    return status, anchor


def _live_card(
    sess: Dict[str, Any], row: Optional[Dict[str, Any]], sid: Optional[str],
    now: datetime, active_repos: AbstractSet[str], lane_issues: Dict[str, str],
) -> Dict[str, Any]:
    """The card for one live session and the state row it claimed, if any.

    Besides the status it carries ``summary``
    (:func:`src.board.cards.card_summary.card_summary`: its line, what it needs, its
    PR; ``None`` for an agent whose conversation cannot be read) and
    ``issue``, the ``repo#N`` of the active-issue marker its session owns
    (``lane_issues``, from :func:`src.board.cards.card_summary.lane_issues`).
    """
    project_dir = sess.get("project_dir")
    project = (row or {}).get("project") or Path(str(project_dir or "")).name
    anchor = (parse_iso(row.get("updated_at")) if row else None) or (
        pty_status.session_started_at(sess)
    )
    tail = ExchangeTail((row or {}).get("transcript_path"))
    status, anchor = derive_card_status(
        row, anchor, now=now, project=project, active_repos=active_repos,
        live_title=sess.get("live_title"),
        last_output_at=sess.get("last_output_at"),
        picker_on_screen=lambda: (
            _plan_picker_on_screen(sess) or _permission_prompt_on_screen(sess) is not None
        ),
        tail=tail,
    )
    if row is None:
        # No hook state yet: the PTY is the only evidence there is.
        status, anchor = pty_status.fallback_status(sess, now) or (status, anchor)
    decision = _decision_kind(sess, status, tail)
    return {
        "session_id": sess.get("session_id"),
        "state_sid": sid,
        "kind": sess.get("kind"),
        "agent": sess.get("agent"),
        "label": sess.get("label") or "",
        "project_dir": project_dir,
        "name": sess.get("name"),
        "alive": bool(sess.get("alive", True)),
        "started_at": sess.get("started_at"),
        "live_title": sess.get("live_title") or "",
        "prompt_title": sess.get("prompt_title") or "",
        "manual_title": sess.get("manual_title") or "",
        "model": session_model_label(sess),
        "neon": on_neon(sess),
        "shared_name": (row or {}).get("name"),
        "shared_name_source": (row or {}).get("name_source"),
        "project": project,
        "status": status,
        "decision": decision,
        "summary": card_summary.card_summary(status, decision, tail, sess.get("agent")),
        "issue": lane_issues.get(str(sess.get("session_id") or "")),
        "age_seconds": age_seconds(anchor, now),
    }


def _decision_kind(sess: Dict[str, Any], status: str, tail: ExchangeTail) -> Optional[str]:
    """What an ``awaiting-decision`` Claude card waits on: ``"plan"`` (the
    plan picker, offered on the Board as a plan card), ``"permission"`` (a
    permission prompt on screen, offered as a permission card to the owner's
    own sessions only) or ``"question"`` (``AskUserQuestion``, or
    Antigravity's ``ask_question``); ``None`` for any other card, or when it
    can't be told. The screen is asked first (cached, and Claude can keep the
    ``ExitPlanMode`` call off disk while its picker is up); a detached
    session has no screen here, so its transcript decides. An Antigravity
    card has no screen reader, so its log decides."""
    if status != card_status.AWAITING_DECISION:
        return None
    agent = _session_agent(sess)
    if agent == "antigravity":
        call = pending_decision_in(tail)
        return _DECISION_KINDS.get(call["name"]) if call else None
    if agent != "claude":
        return None
    if _plan_picker_on_screen(sess):
        return "plan"
    if _permission_prompt_on_screen(sess) is not None:
        return "permission"
    call = pending_decision_in(tail)
    return _DECISION_KINDS.get(call["name"]) if call else None


def _external_card(
    sid: str, row: Dict[str, Any], now: datetime, active_repos: AbstractSet[str], *,
    claimed_transcripts: AbstractSet[str], live_launcher_session_ids: AbstractSet[str],
) -> Optional[Dict[str, Any]]:
    """The external card for an unclaimed state row, or ``None`` when it is
    cold or its process cannot be shown to still exist."""
    stamp = parse_iso(row.get("updated_at"))
    if stamp is None or now - stamp > STATE_STALE_AFTER:
        return None  # cold leftovers: not worth a card
    cwd = row.get("cwd")
    project = row.get("project") or Path(str(cwd or "")).name
    tail = ExchangeTail(row.get("transcript_path"))
    status, anchor = derive_card_status(
        row, stamp, now=now, project=project, active_repos=active_repos,
        process_confirmed=False, tail=tail,
    )
    externally_live, reason = _external_row_liveness(
        row, now,
        claimed_transcripts=claimed_transcripts,
        live_launcher_session_ids=live_launcher_session_ids,
    )
    if not externally_live:
        log_once(
            _LOGGED_SUPPRESSED_ROWS, sid, _SUPPRESSED_LOG_CAP, logger.info,
            "ℹ️ Board suppressed unverifiable state row %s (%s, %s): %s",
            sid[:8], project, status, reason,
        )
        return None
    return {
        "session_id": None,
        "kind": "external",
        "agent": _row_agent(row),
        "project_dir": cwd,
        "name": str(project),
        # The row carries no pid and the session-host does not own the
        # process, so liveness is unknown: ``None``, never ``False``.
        "alive": None,
        "started_at": None,
        "live_title": "",
        "prompt_title": "",
        "manual_title": "",
        "shared_name": row.get("name"),
        "shared_name_source": row.get("name_source"),
        "project": str(project),
        "status": status,
        "summary": card_summary.card_summary(status, None, tail, _row_agent(row)),
        "age_seconds": age_seconds(anchor, now),
        # Only a literal ``true`` counts: a row written before the hook
        # recorded the flag, or any other value, is an ordinary session.
        "job_run": row.get("job_run") is True,
    }

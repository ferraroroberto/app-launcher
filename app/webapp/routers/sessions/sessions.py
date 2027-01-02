"""Live PTY sessions — list, stop, upload image, WebSocket proxy.

The WS proxy re-applies auth inline via ``middleware.ws_terminal_gate``:
Starlette middleware doesn't see WebSocket handshakes, so the Tailscale
+ bearer + passkey checks live there too (shared with
``desktop_screen.screen_ws``, the other terminal-grade WebSocket).

Split off a single-file god-router (``/codebase-audit``): the
voice-dictation, screenshot-OCR, and hub read-aloud proxy endpoints live
in :mod:`app.webapp.routers.machine.voice_ocr_tts` (mounted here via
``include_router`` so ``app/webapp/server.py`` still registers one
``sessions.router``) — the same pattern ``app.webapp.routers.jobs.jobs`` uses
for its own webhook/run-store split.
"""

from __future__ import annotations

import asyncio
import functools
import json
import logging
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from fastapi import (
    APIRouter,
    File,
    HTTPException,
    Request,
    Response,
    UploadFile,
    WebSocket,
)
from starlette.requests import ClientDisconnect
from starlette.websockets import WebSocketDisconnect
from websockets.asyncio.client import connect as ws_connect
from websockets.exceptions import InvalidHandshake

from app.webapp import compact_quit, session_delivery
from app.webapp.hot_poll import BuildSteps, hot_poll
from app.webapp.route_pools import OUTBOUND, SESSION_HOST, run_on
from app.webapp.routers._helpers import (
    PROJECT_ROOT,
    attach_provider_web_urls,
    audit_off_loop,
    client_ip,
    client_ip_ws,
    maybe_json,
    mirror_url,
)
from app.webapp.routers.life_os import life_os_conversations, life_os_names
from app.webapp.routers.machine import voice_ocr_tts
from app.webapp.terminal_input import KeystrokeTimer, audit_after_pending, audit_later
from src import audit, board, instance_role
from src.board.cards import answer_jobs, card_summary, lane_steer
from src.board.owner import owner_checks
from src.chief.lanes import lane_handover
from src.chief.planning import answers as chief_answers
from src.clients import hub_url
from src.clients import session as session_client
from src.launching import agy_models, launcher
from src.middleware import ws_terminal_gate
from src.monitoring import lane_load
from src.safe_files.safe_body import limited_upload
from src.session_host_paths import sha_contains_commit
from src.session_model import attach_models
from src.session_view import context_snapshot, lane_links
from src.usage import origin as usage_origin
from src.webapp_config import WebappConfig

#: The session-host's own limit for one attached file.
MAX_IMAGE_BYTES = 12 * 1024 * 1024

logger = logging.getLogger(__name__)
router = APIRouter()
router.include_router(voice_ocr_tts.router)

# Whether the last sessions poll failed to place its sessions in Board
# columns, so a persistent failure logs once per healthy→failing transition
# instead of on every 5 s poll.
_board_columns_failing = False


def _session_board_columns(
    cfg: WebappConfig,
    sessions: List[Dict[str, Any]],
    state_rows: Dict[str, Dict[str, Any]],
) -> Optional[Dict[str, Dict[str, Any]]]:
    """Each session's Board column + status + age, or ``None`` when unknowable."""
    global _board_columns_failing
    active_issues_file = Path(cfg.sessions_state_file).with_name("active-issues.json")
    try:
        active = board.read_active_issues(active_issues_file)
        columns = board.session_board_columns(
            sessions, state_rows, active["rows"],
            fleet_config_dir=Path(cfg.fleet_config_dir),
        )
    except Exception as exc:
        if not _board_columns_failing:
            logger.warning(f"⚠️ Coding sessions: Board status unavailable: {exc}")
        _board_columns_failing = True
        return None
    if _board_columns_failing:
        logger.info("ℹ️ Coding sessions: Board status available again")
    _board_columns_failing = False
    return columns


def _chief_questions(cfg: WebappConfig) -> Optional[int]:
    """The chief's unanswered questions, fleet-wide, or ``None`` when
    the plan can't be read: unknown, never zero."""
    try:
        plan = chief_answers.read_plan_with_answers(
            Path(cfg.chief_plan_file), cfg.github_owner
        )
    except Exception as exc:
        logger.warning(f"⚠️ chief questions unavailable: {exc.__class__.__name__}")
        return None
    return chief_answers.unanswered_count(plan)


def _owner_checks() -> Optional[int]:
    """Owner checks waiting on the owner, fleet-wide, or ``None`` when no list
    has landed or it can't be read: unknown, never zero."""
    try:
        return owner_checks.needs_count()
    except Exception as exc:
        logger.warning(f"⚠️ owner checks unavailable: {exc.__class__.__name__}")
        return None


def _lane_readings(cfg: WebappConfig, sessions: List[Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
    """Each session's CPU and memory reading; a session without one is unknown."""
    try:
        return lane_load.readings(
            hub_url.base_url(cfg),
            [(str(s.get("session_id") or ""), s.get("issue") or "") for s in sessions],
        )
    except Exception as exc:
        logger.warning(f"⚠️ lane load unavailable: {exc.__class__.__name__}")
        return {}


def _context_percents(
    cfg: WebappConfig, conversations: Dict[str, str]
) -> Dict[str, Optional[int]]:
    """Each session's context use, by session id, from its conversation's file."""
    state_file = Path(cfg.sessions_state_file)
    return {
        sid: context_snapshot.read_percent(state_file, conversation)
        for sid, conversation in conversations.items()
    }


@router.get("/api/claude-code/sessions")
async def claude_sessions(request: Request) -> Dict[str, Any]:
    """List launcher-owned PTY sessions (public, token-gated).

    Each session is joined with the shared cross-tab title as ``shared_name``/``shared_name_source`` — the same
    agent-aware claim walk the Board tab's ``merge_sessions()`` uses
    (``board.attach_shared_names``), so a live session resolves to the same
    state row — and therefore shows the same title — on both tabs.

    Each also carries ``board_column`` (``claude_turn`` / ``your_turn``) and
    ``board_status`` (the Board card's status, e.g. ``stalled``), so the
    Coding tab's rows show the Board's "needs you" / "stalled" chips from
    this poll alone. ``board_age_seconds`` is the card's
    last-activity age, the number the Board's own row prints. All three are
    ``None`` when the Board placement could not be worked out: unknown, never
    "normal".

    ``restart`` is why the session menu offers no Restart (``None`` when it
    does): the same refusal the restart route applies, so the item shows
    only where the route would act.

    ``chief_lane`` is ``true`` on a session the chief manages (the menus offer
    Release, the row wears the chief chip), ``false`` on one that can be handed
    to it, and ``None`` where neither applies or the lane list can't be read.

    ``issue_url`` is the page of the session's ``issue`` on its repo's own host
    and ``has_brief`` whether the lane's dispatch brief is on file: the menus'
    Issue and Brief items.

    ``last_turn_at`` is the epoch second of the session's newest
    real conversation line, read from its transcript, or ``None`` when that
    can't be read. The Telegram sheet's "Last activity" shows it;
    ``last_output_at`` is the PTY's last paint and stays the host's own.

    ``load`` is the session's lane's CPU share and memory from the hub
    (``percent``, ``hot``, ``cores_used``, ``cores``, ``memory_mb``), smoothed;
    ``None`` is no reading, never zero.

    ``context_percent`` is how full the context window is, as the session's
    statusline last reported it; ``None`` is unknown, never zero.

    ``composer_dirty`` / ``composer_dirty_since`` are the
    session-host's own, passed through; a session-host too old to send them
    reads as ``None`` (unknown).

    ``chief_questions`` is how many of the chief's questions no
    device has answered yet, fleet-wide, so the Board tab's badge counts them
    from every tab; ``None`` when the plan can't be read. It is computed from
    the same plan reader and answered marks as ``/api/board/chief-plan``.

    ``owner_checks`` is how many owner checks (both kinds) still wait on the
    owner, the cached list ``/api/board`` carries minus the items answered
    Later or Problem, so the badge counts them from every tab; ``None`` until
    a list has landed.

    Built through :class:`app.webapp.hot_poll.HotPoll`: ``stale``
    is ``true`` when the build ran past its deadline and this is the last
    good list, ``age_seconds`` old.
    """
    cfg: WebappConfig = request.app.state.webapp_config
    poll = hot_poll(request.app.state, "GET /api/claude-code/sessions")
    return await poll.get(functools.partial(_build_sessions_payload, cfg))


async def _build_sessions_payload(cfg: WebappConfig, steps: BuildSteps) -> Dict[str, Any]:
    try:
        sessions = await steps.run(
            "list_sessions", session_client.list_sessions, cfg.session_host_port
        )
    except session_client.SessionHostError as exc:
        logger.debug(f"session list failed: {exc}")
        sessions = []
    if sessions:
        await steps.run("attach_provider_web_urls", attach_provider_web_urls, sessions, cfg)
        state = await steps.run(
            "read_sessions_state", board.read_sessions_state, Path(cfg.sessions_state_file)
        )
        columns = await steps.run(
            "session_board_columns", _session_board_columns, cfg, sessions, state["rows"]
        )
        sessions = board.attach_shared_names(sessions, state["rows"])
        # The Board card's `issue`, so sessionTitle() can name a session whose
        # live title is a bare shell path the same way on both tabs.
        active = await steps.run(
            "read_active_issues", board.read_active_issues,
            Path(cfg.sessions_state_file).with_name("active-issues.json"),
        )
        # No claim states: a marker is dead only when its owner is gone, and
        # these owners are the live sessions themselves.
        issues = card_summary.lane_issues(active["rows"], {})
        for sess in sessions:
            sess["issue"] = issues.get(str(sess.get("session_id") or ""))
        await steps.run("lane_links", lane_links.attach, sessions, Path(cfg.projects_dir))
        sessions = await steps.run(
            "attach_last_turn", board.attach_last_turn, sessions, state["rows"]
        )
        # The model's display name, for the chat header's pill: the
        # transcript's newest answer first, then the spawn flags.
        sessions = await steps.run(
            "attach_transcript_model", board.attach_transcript_model, sessions, state["rows"]
        )
        # An agy session's model name comes from the CLI's catalog, which
        # otherwise only a config load fills: after a restart the pill would be
        # missing until one had landed.
        if agy_models.never_read() and any(
            s.get("agent") == agy_models.AGENT_ID for s in sessions
        ):
            await steps.run("read_agy_models", agy_models.antigravity_specs)
        sessions = attach_models(sessions)
        # A model switch under way or unconfirmed, so the chip follows it from
        # the row it already reads and a reload shows the same state.
        switches = await steps.run("read_model_switches", answer_jobs.model_switches)
        marks = await steps.run(
            "read_chief_marks", lane_handover.read_marks, Path(cfg.chief_managed_file))
        managed = None if marks is None else set(marks)
        loads = await steps.run("lane_load", _lane_readings, cfg, sessions)
        conversations = {
            str(s.get("session_id")): board.state_sid_for_session(
                sessions, state["rows"], str(s.get("session_id"))) or ""
            for s in sessions
        }
        contexts = await steps.run("session_context", _context_percents, cfg, conversations)
        for sess in sessions:
            sess["context_percent"] = contexts.get(str(sess.get("session_id")))
            sess["chief_lane"] = lane_handover.managed_state(sess, managed)
            sess["model_switch"] = switches.get(str(sess.get("session_id")))
            sess["load"] = loads.get(str(sess.get("session_id")))
            sess["compact_quit"] = compact_quit.status(str(sess.get("session_id")))
            # A session-host that predates the composer fields sends none: that
            # is unknown, never "nothing typed".
            sess.setdefault("composer_dirty", None)
            sess.setdefault("composer_dirty_since", None)
            placed = (columns or {}).get(str(sess.get("session_id")))
            sess["board_column"] = placed["column"] if placed else None
            sess["board_status"] = placed["status"] if placed else None
            sess["board_age_seconds"] = placed.get("age_seconds") if placed else None
            conversation = conversations[str(sess.get("session_id"))]
            sess["restart"] = lane_steer.session_restart_refusal(
                {**sess, "state_sid": conversation})
    questions = await steps.run("chief_questions", _chief_questions, cfg)
    owner = await steps.run("owner_checks", _owner_checks)
    return {"sessions": sessions, "chief_questions": questions, "owner_checks": owner}


@router.post("/api/claude-code/sessions/{sid}/stop")
async def stop_claude_session(sid: str, request: Request) -> Dict[str, Any]:
    """Stop a PTY session — graceful /quit then force-fallback (public, token-gated)."""
    cfg: WebappConfig = request.app.state.webapp_config
    body = await maybe_json(request)
    mode = str(body.get("mode") or "quit")
    try:
        return await quit_session(cfg, sid, mode, client_ip(request))
    except session_client.SessionHostError as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc))


async def quit_session(cfg: WebappConfig, sid: str, mode: str, client: str) -> Dict[str, Any]:
    """The stop path: close the mirror window, stop on the session-host, audit."""
    # Every stop now closes the window, so
    # always Win32-close the PC mirror window. close_mirror_window
    # first tries the HWND stashed at spawn time, then falls back to a fresh
    # title-scan of live windows so it works even after a webapp
    # restart wiped the in-memory registry. Best-effort: swallow any exception
    # so a busted HWND can't keep the session alive. The cooperative WS
    # shutdown the session-host fires is a further fallback for when no
    # matching window is on the desktop.
    #
    # Runs the Win32 EnumWindows/GetWindowText/PostMessage walk off the event
    # loop — every other blocking Win32/session-host call in this
    # file (mirror_claude_session's own open_or_focus_mirror_window, the
    # session_client.stop below, .submit_input, .write) already is, and per
    # this file's own policy, stalling the loop here stalls every other live
    # session's WebSocket pump.
    try:
        posted = await run_on(OUTBOUND, launcher.close_mirror_window, sid)
        logger.debug(
            f"close_mirror_window({sid[:8]}) returned {posted}; "
            f"forwarding stop({mode!r}) to session-host"
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning(f"🛑 mirror window close raised for {sid[:8]}: {exc}")
    result = await run_on(SESSION_HOST,
        session_client.stop, cfg.session_host_port, sid, mode
    )
    await audit_off_loop(
        audit.audit_event,
        "session_stop", session=sid, mode=mode, client=client,
    )
    await audit_off_loop(audit.session_log, sid, "stop", mode=mode)
    return result


@router.post("/api/claude-code/sessions/{sid}/rename")
async def rename_claude_session(sid: str, request: Request) -> Dict[str, Any]:
    """Set or clear a manual title override for a session.

    Wins over every auto-derived title (``live_title``/``prompt_title``/
    ``shared_name``) in the client's precedence (``sessions.js::sessionTitle``)
    — the one rename path that works identically across every launcher-
    supported agent, including detached (``kind=remote``) sessions, since it
    needs no agent-native OSC title support. An empty ``title`` clears the
    override, reverting to the automatic precedence.
    """
    cfg: WebappConfig = request.app.state.webapp_config
    body = await maybe_json(request)
    title = str(body.get("title") or "").strip()
    try:
        result = await run_on(SESSION_HOST,
            session_client.rename, cfg.session_host_port, sid, title
        )
    except session_client.SessionHostError as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc))
    await audit_off_loop(
        audit.audit_event, "session_rename", session=sid, client=client_ip(request)
    )
    # A session that has a Life OS conversation open gives it the same name.
    # The rename above already happened and stands whatever this finds;
    # the reply says only when there was a conversation to name.
    if title:
        try:
            sessions = await run_on(SESSION_HOST, session_client.list_sessions, cfg.session_host_port)
        except session_client.SessionHostError as exc:
            logger.warning("⚠️ Session rename: the session list was unavailable, so the Life OS "
                           "conversation title was not updated (%s)", exc)
        else:
            life_os_sync = await life_os_conversations.sync_session_title(
                cfg, sessions, sid, title, client_ip(request))
            if life_os_sync:
                result = {**result, "life_os_sync": life_os_sync}
            # Not recorded yet: the name waits for its conversation.
            await life_os_names.remember_session_name(cfg, sessions, sid, title, life_os_sync)
    else:
        await life_os_names.remember_session_name(cfg, [], sid, "", None)
    return result


@router.post("/api/claude-code/sessions/{sid}/mirror")
async def mirror_claude_session(sid: str, request: Request) -> Dict[str, Any]:
    """Open (or focus) the PC mirror window for an existing session.

    Desktop parity with the launch flow: clicking a session row on a desktop
    browser should get the same dedicated Edge ``--app`` window a *new*-session
    launch opens (``should_mirror_to_pc``), not render the terminal inside the
    user's own browser — so closing it can't tear down the controlling window.
    A second click focuses the live window rather than spawning a duplicate
    (the HWND registry is keyed by sid; a duplicate would orphan the first).
    Stop still closes it — the open path registers the HWND exactly as the
    launch path does.

    The phone never calls this (it streams in-page). When local-window
    mirroring is disabled (``claude_show_local_window`` false) the launch flow
    opens no window either, so this returns ``mirrored: false`` and the caller
    falls back to the in-page terminal — preserving the old behaviour for that
    config.
    """
    cfg: WebappConfig = request.app.state.webapp_config
    if not cfg.claude_show_local_window:
        return {"mirrored": False, "reason": "local window mirroring disabled"}
    # A disposable instance must never spawn an Edge window or focus the
    # canonical instance's windows. Report ``mirrored`` so the desktop client
    # still skips the in-page terminal, but touch no window.
    if instance_role.is_disposable():
        return {"mirrored": True, "action": "skipped"}
    pc_url = mirror_url(request, cfg, sid)
    # Runs the win32 focus/spawn off the event loop; the spawn returns as soon
    # as Edge is launched (its HWND poll is a daemon thread), so this is quick.
    action = await run_on(OUTBOUND,
        launcher.open_or_focus_mirror_window, pc_url, sid
    )
    await audit_off_loop(
        audit.audit_event,
        "session_mirror", session=sid, action=action, client=client_ip(request),
    )
    return {"mirrored": True, "action": action}


@router.post("/api/claude-code/sessions/{sid}/image")
async def session_image(
    sid: str, request: Request, file: UploadFile = File(...)
) -> Dict[str, Any]:
    """Upload an image into a session (Tailscale-only + passkey).

    ``?inline=1`` (compose bar open) tells the session-host to skip the
    paste-into-PTY step and just return the stored path so the browser
    can drop it into the compose textarea for review.
    """
    cfg: WebappConfig = request.app.state.webapp_config
    inline = request.query_params.get("inline") in ("1", "true")
    started = time.perf_counter()
    content = await limited_upload(file, MAX_IMAGE_BYTES)
    received = time.perf_counter()
    try:
        result = await run_on(SESSION_HOST,
            session_client.upload_image,
            cfg.session_host_port,
            sid,
            file.filename or "image.png",
            content,
            file.content_type or "application/octet-stream",
            inline,
        )
    except session_client.SessionHostError as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc))
    # The read/forward split: a slow attach is either the phone's link (read)
    # or the hop to the session-host (forward).
    logger.info(
        "ℹ️ image upload %s: %d B, read %.0f ms, forward %.0f ms",
        sid[:8], len(content),
        (received - started) * 1000, (time.perf_counter() - received) * 1000,
    )
    await audit_off_loop(
        audit.session_log,
        sid, "image", path=result.get("path"), bytes=len(content), inline=inline,
    )
    return result


class _LargeUploadTooBig(Exception):
    """Raised from the forwarding stream once a large upload passes the limit."""


def _mb(n: int) -> str:
    """"34.7 MB": one decimal, the composer's own wording (attach-batch.js)."""
    return f"{round(n / (1024 * 1024), 1):g} MB"


@router.post("/api/claude-code/sessions/{sid}/large-file")
async def session_large_file(sid: str, request: Request) -> Dict[str, Any]:
    """Stream a large file onto the machine for a session.
    Tailscale-only + passkey, like ``/image``.

    The body is the raw file (``?name=`` carries its filename) and is relayed
    to the session-host as it arrives, so neither process holds it whole. The
    limit is ``large_upload_max_mb``: a declared ``Content-Length`` over it is
    refused before anything moves, and the relayed byte count is checked again
    as it streams. The session-host returns the stored path; the composer turns
    it into a line telling the agent to use the file by path, not to read it.
    """
    cfg: WebappConfig = request.app.state.webapp_config
    limit = cfg.large_upload_max_mb * 1024 * 1024
    too_big = f"limit {cfg.large_upload_max_mb} MB"
    declared = request.headers.get("content-length", "")
    if declared.isdigit() and int(declared) > limit:
        raise HTTPException(status_code=413, detail=f"{_mb(int(declared))}, {too_big}")
    supported = await run_on(SESSION_HOST,
        session_client.supports_large_upload, cfg.session_host_port
    )
    if supported is None:
        raise HTTPException(status_code=503, detail="session-host unreachable")
    if not supported:
        # The session-host is excluded from the webapp's restart, so it can
        # run a build older than this route for days.
        raise HTTPException(
            status_code=501,
            detail="session-host restart needed: the running build predates large-file upload",
        )
    received = 0

    async def chunks():
        nonlocal received
        async for chunk in request.stream():
            received += len(chunk)
            if received > limit:
                raise _LargeUploadTooBig()
            yield chunk

    name = request.query_params.get("name") or "file"
    try:
        result = await session_client.upload_large_file(
            cfg.session_host_port, sid, name, chunks(), limit
        )
    except _LargeUploadTooBig:
        raise HTTPException(status_code=413, detail=f"over {_mb(limit)}, {too_big}")
    except ClientDisconnect:
        # The phone cancelled (a tap on the busy 📎) or lost the link;
        # the session-host has already dropped its partial file.
        logger.info(f"ℹ️ large upload to {sid[:8]} interrupted by the client after {received} B")
        raise HTTPException(status_code=400, detail="upload interrupted by the client")
    except session_client.SessionHostError as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc))
    await audit_off_loop(
        audit.session_log,
        sid, "large_file", path=result.get("path"), bytes=result.get("bytes"),
        client=client_ip(request),
    )
    return result


# The squash-merge that gave the session-host its detached-session input path
# (``RemoteSession.submit_input`` behind the kind-agnostic ``/input`` route). A session-host whose loaded
# ``git_sha`` does not contain it
# answers a detached Send with an unhandled ``AttributeError`` — a bare 500.
_DETACHED_INPUT_COMMIT = "1cf17209c86885ff3a488bd2501e26e8a69c4580"


def _classify_input_500(port: int, sid: str, detail: str) -> Tuple[int, str]:
    """Name a session-host 500 on ``/input`` when the facts allow.

    The first real-device Send hit a session-host still running a build from
    before detached input existed; the phone saw only "session-host HTTP 500".
    That condition is established here from two facts, never from the 500
    alone: the target is a detached (``remote``) session, and the host's
    loaded ``git_sha`` does not contain :data:`_DETACHED_INPUT_COMMIT`. Then
    it is a **501** saying a restart is needed. A PTY target, or a host that
    already has the feature (the new path genuinely failed), keeps the
    original 500 untouched. When either fact can't be established for a
    detached target, the 500 says so — unknown, not stale.
    """
    try:
        kind = session_client.get_session(port, sid).get("kind")
    except session_client.SessionHostError as exc:
        logger.warning(f"⚠️ input 500 on {sid[:8]}: session kind unresolved ({exc})")
        return 500, detail
    if kind != "remote":
        return 500, detail
    identity = session_client.identity(port) or {}
    host_sha = str(identity.get("git_sha") or "")
    contains = (
        sha_contains_commit(PROJECT_ROOT, host_sha, _DETACHED_INPUT_COMMIT)
        if host_sha and host_sha != "unknown" else None
    )
    if contains is False:
        logger.info(
            f"ℹ️ detached send to {sid[:8]} refused: session-host {host_sha} "
            f"predates detached input ({_DETACHED_INPUT_COMMIT[:7]})"
        )
        return 501, (
            f"session-host restart needed: the running build ({host_sha}) "
            f"predates detached Send message"
        )
    if contains is None:
        logger.warning(
            f"⚠️ detached send to {sid[:8]} failed with 500; could not confirm "
            f"whether session-host {host_sha or '(unreachable)'} has detached input"
        )
        return 500, (
            f"{detail} (could not confirm whether the running session-host "
            f"supports detached Send message)"
        )
    return 500, detail


@router.post("/api/claude-code/sessions/{sid}/input")
async def session_input(sid: str, request: Request, response: Response) -> Dict[str, Any]:
    """Write composed text into a session's PTY (Tailscale-only + passkey).

    The Board drawer's reply path — chief's only way to steer a running
    worker. Body: ``{"data": str, "submit": bool}``. One call to the
    session-host, which owns the whole framing + settle-then-submit
    sequence (``PtySession.submit_input``, ported from the compose bar's
    ``framePaste``/``sendSubmit``/``bulkSettle``): bracketed-paste framing
    only when the PTY's own output says bracketed-paste mode is on, the
    submitting CR as its own separate write, and — for a bulk payload —
    held back until the paste's ingest visibly settles instead of racing
    it. Writing the text and the CR back-to-back with no settle logic lets
    a bulk/multi-line steer sit unsubmitted as a ``[Pasted text #N]`` chip
    while the API reports ``{"ok": true}``, which is exactly the failure
    this sequencing must prevent.

    ``data`` may be blank when ``submit`` is true — a bare submit against
    whatever is already sitting in the composer, with no text write. This is
    the recovery path for a message stranded by the exact race above:
    without it, the only way to release it is tapping the phone's own
    compose Send by hand. Blank ``data`` with ``submit`` false is still a
    400 — there would be nothing to do.

    ``"await_ready": true`` (the voice connector's sends) first waits for a
    session still booting, then watches the turn start and repeats a dropped
    submit once, bare (:mod:`app.webapp.session_delivery`); a turn that never
    started with the text still in the composer answers ``reason:
    "not_started"``.

    ``{"ok": true}`` means the write (and, if requested, the submit) were
    actually accepted by a live session — the session-host reports a dead/
    exited session as a 409 instead of unconditionally claiming delivery,
    and that propagates through the ``except`` below rather than a false
    200.

    A 200 carries the session-host's whole verdict (``delivered``/
    ``ingested``/``submitted``/``submit_confirmed``/``reason``):
    ``reason: "unverified"`` means no verification was performed (a short
    payload or a bare submit), and anything other than ``"ok"`` means the
    submit was **not** confirmed. A payload the terminal never echoed back
    is a 502, not a 200 — ``{"ok": true}`` must never mean only "the write
    didn't raise" when the terminal's own echo is the actual proof of
    delivery. Callers that need certainty should treat anything other than
    ``reason: "ok"`` as unconfirmed and check the exchange themselves.

    ``reason: "deferred"`` (HTTP **202**) means the payload is in the
    composer but the agent was still working, so the submitting CR is with
    a bounded background watcher that will press Enter once the agent
    settles, or at once for an agent that queues type-ahead — the message
    is in flight, not stranded, and never fires a CR blind mid-repaint the
    way a flat ``settle_cap`` would. The watcher's own verdict (``ok``, with
    ``queued`` when the agent queued it / ``unverified`` / ``defer_timeout``
    / ``defer_vanished`` / ``defer_unclear`` / ``defer_failed``) lands on
    the session's ``last_input``, readable via the session list, so a
    caller follows it up there rather than by holding this request open.

    ``delivered`` means the input reached the *agent*, so it is never
    ``true`` beside a requested submit that was not sent — ``deferred`` and
    every watcher give-up (``defer_timeout`` et al.) read
    ``delivered: false``. ``submit_state`` names the submit's fate in one
    field: ``confirmed`` / ``unconfirmed`` (sent, nothing verified it) /
    ``pending`` (with the watcher) / ``not_submitted`` / ``not_requested``.
    ``ok: true`` only means a live session accepted the request. Full table:
    ``docs/jobs/board.md``.
    """
    cfg: WebappConfig = request.app.state.webapp_config
    payload = await maybe_json(request)
    text, submit = _input_payload(payload)
    try:
        if payload.get("await_ready") is True and text and submit:
            result = await session_delivery.send_when_ready(cfg.session_host_port, sid, text)
        else:
            result = await run_on(SESSION_HOST,
                session_client.send_input, cfg.session_host_port, sid, text, submit
            )
    except session_client.SessionHostError as exc:
        raise await _input_refused(cfg, sid, exc, text, submit)
    verdict = result if isinstance(result, dict) else {}
    await _audit_input(request, sid, text, submit, verdict)
    if verdict.get("reason") == session_client.INPUT_DEFERRED:
        # Mirror the session-host's 202: accepted, submit still in
        # flight with the watcher — not the completed delivery a 200 implies.
        response.status_code = 202
    return {
        "ok": True,
        "bytes": len(text),
        "submit": submit,
        **{k: v for k, v in verdict.items() if k != "ok"},
    }


@router.delete("/api/claude-code/sessions/{sid}/pending-input/{entry_id}")
async def session_discard_pending_input(
    sid: str, entry_id: str, response: Response, request: Request
) -> Dict[str, Any]:
    """Discard a message the agent has not taken yet (Tailscale-only + passkey).

    ``entry_id`` is one of the ``pending_input`` entries the Chat view reads
    off the transcript response. The session-host decides whether the keys
    can go in now and presses them; nothing here touches the PTY. 200 means
    it is gone (``ids`` names every entry that went with it: a queue comes
    out of the agent as one block), 202 that the composer is cleared at the
    watcher's next safe moment. Already taken is a 404 and not possible now
    a 409, each with the session-host's own detail.
    """
    cfg: WebappConfig = request.app.state.webapp_config
    try:
        result = await run_on(SESSION_HOST,
            session_client.discard_pending_input, cfg.session_host_port, sid, entry_id
        )
    except session_client.SessionHostError as exc:
        await audit_off_loop(
            audit.session_log, sid, "discard_pending", entry=entry_id,
            reason="refused", status=exc.status, detail=str(exc)[:200],
        )
        raise HTTPException(status_code=exc.status, detail=str(exc))
    body = result if isinstance(result, dict) else {}
    await audit_off_loop(
        audit.session_log, sid, "discard_pending", entry=entry_id,
        reason=body.get("reason"), ids=body.get("ids"),
    )
    if body.get("reason") == "discarding":
        response.status_code = 202
    return {"ok": True, **body}


async def _audit_input(
    request: Request, sid: str, text: str, submit: bool, verdict: Dict[str, Any],
) -> None:
    """Audit the verdict, not just the byte count: the three stalled
    sessions' logs recorded `bytes=6637 submit=True` for steers that were
    never submitted, which made the incident invisible in hindsight."""
    await audit_off_loop(
        audit.session_log, sid, "input", bytes=len(text), submit=submit,
        reason=verdict.get("reason"),
        submit_confirmed=verdict.get("submit_confirmed"),
        preview=text[:120] or None,
        origin=usage_origin.declared(request.headers),
    )


def _input_payload(body: Dict[str, Any]) -> Tuple[str, bool]:
    """``(text, submit)`` from an input body; blank text means a bare submit."""
    data = body.get("data")
    if not isinstance(data, str):
        raise HTTPException(status_code=400, detail="data must be a string")
    submit = bool(body.get("submit", True))
    text = data if data.strip() else ""
    if not text and not submit:
        raise HTTPException(status_code=400, detail="data must be a non-empty string")
    return text, submit


async def _input_refused(
    cfg: WebappConfig, sid: str, exc: session_client.SessionHostError, text: str, submit: bool,
) -> HTTPException:
    """Audit a refused input and return the HTTP error to raise for it."""
    status, detail = exc.status, str(exc)
    if exc.status == 500:
        status, detail = await run_on(SESSION_HOST,
            _classify_input_500, cfg.session_host_port, sid, detail
        )
    # Includes the 502 the host raises for a payload it wrote but never
    # saw echoed — audited too, since a *failed* steer is the
    # event worth finding in the log afterwards.
    await audit_off_loop(
        audit.session_log, sid, "input", bytes=len(text), submit=submit,
        reason="stale_host" if status == 501 else "error", detail=detail[:200],
    )
    return HTTPException(status_code=status, detail=detail)


@router.websocket("/api/claude-code/sessions/{sid}/ws")
async def proxy_session_ws(websocket: WebSocket, sid: str) -> None:
    """Tailscale-only + passkey-gated WebSocket proxy to the session-host.

    Browser ⇄ webapp ⇄ session-host. The webapp is the single auth
    choke point — WebSockets bypass the HTTP middleware, so the same
    Tailscale + bearer + passkey checks are re-applied here.
    """
    cfg: WebappConfig = websocket.app.state.webapp_config

    # Accept first, *then* gate — so the browser receives the close
    # code + reason and can show a clear message instead of a bare
    # "Disconnected" (closing before accept just fails the handshake).
    # security-exempt: ws_terminal_gate below refuses another site's page before the first send
    await websocket.accept()

    refusal = ws_terminal_gate(websocket, label="terminal")
    if refusal is not None:
        await websocket.close(code=refusal[0], reason=refusal[1])
        return

    # The client declares its role: only the PC mirror window says role=pc,
    # and the session-host ignores its resize frames so it never fights the
    # in-page terminal over the PTY size. A loopback address is not a
    # mirror: a desktop browser's in-page terminal also arrives over
    # loopback and must still size the PTY to its own xterm, or a
    # full-screen TUI paints against the wrong grid.
    declared = (websocket.query_params.get("role") or "").strip().lower()
    role = "pc" if declared == "pc" else "phone"
    logger.info(f"🔌 WS proxy {sid[:8]} role={role}")
    upstream_url = session_client.ws_url(
        cfg.session_host_port, sid, role,
        order=websocket.query_params.get("order") or "",
    )
    try:
        async with ws_connect(upstream_url) as upstream:
            # Off the event loop via audit_off_loop — and gating first
            # paint on THIS connection too, since the pump doesn't start
            # until these return.
            await audit_off_loop(
                audit.audit_event,
                "ws_open", session=sid, client=client_ip_ws(websocket),
            )
            await audit_off_loop(
                audit.session_log, sid, "ws_open", client=client_ip_ws(websocket)
            )
            timer = KeystrokeTimer(sid) if cfg.terminal_timing_log else None
            await _proxy_websocket(websocket, upstream, sid, timer)
    except (OSError, WebSocketDisconnect, InvalidHandshake) as exc:
        # InvalidHandshake covers an upstream WS upgrade rejected at the
        # HTTP layer — e.g. the session-host answering 403 for a reaped
        # or unknown session (InvalidStatus). Same "upstream not usable"
        # condition as OSError; map it to the clean 4502 close instead of
        # letting it escape as an unhandled ASGI traceback.
        logger.debug(f"WS proxy {sid[:8]} ended: {exc}")
        try:
            await websocket.close(
                code=4502, reason="session-host unreachable"
            )
        except RuntimeError:
            pass
    finally:
        # Behind this connection's queued input lines, so the log stays in order.
        await audit_after_pending(audit.session_log, sid, "ws_close")


async def _proxy_websocket(
    client: WebSocket, upstream, sid: str, timer: Optional[KeystrokeTimer] = None,
) -> None:
    """Pump frames both ways between the browser and the session-host.

    Server→client frames are raw terminal output. Client→server frames are
    JSON control messages. An ``input`` frame is forwarded first and audited
    after, on the terminal's own writer, so a keystroke never waits for a
    thread or a disk. A ``timing`` frame is the browser's own measurement:
    logged while ``timer`` is set, never forwarded.
    """

    async def client_to_upstream() -> None:
        while True:
            raw = await client.receive_text()
            received = time.perf_counter()
            try:
                msg = json.loads(raw)
            except (ValueError, TypeError):
                msg = None
            kind = msg.get("type") if isinstance(msg, dict) else None
            if kind == "timing":
                if timer is not None:
                    timer.browser_report(msg)
                continue
            await upstream.send(raw)
            if kind == "input":
                if timer is not None:
                    timer.forwarded(received, time.perf_counter())
                audit_later(audit.session_input, sid, str(msg.get("data") or ""))

    async def upstream_to_client() -> None:
        async for message in upstream:
            if timer is not None:
                timer.output()
            if isinstance(message, bytes):
                message = message.decode("utf-8", errors="replace")
            await client.send_text(message)
        # session-host closed its side (session ended) — close the browser.
        await client.close(code=4000)

    c2u = asyncio.create_task(client_to_upstream())
    u2c = asyncio.create_task(upstream_to_client())
    done, pending = await asyncio.wait(
        {c2u, u2c}, return_when=asyncio.FIRST_COMPLETED
    )
    for task in pending:
        task.cancel()
    for task in done:
        exc = task.exception()
        if exc and not isinstance(exc, WebSocketDisconnect):
            logger.debug(f"WS proxy {sid[:8]} task ended: {exc}")

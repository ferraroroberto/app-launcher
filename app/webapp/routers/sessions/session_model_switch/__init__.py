"""Coding tab: switching a live session's model from the Chat view's model chip
(split out of ``session_screen.py``).

``POST /api/claude-code/sessions/{sid}/model`` refuses what it can before
anything is typed or stored, then accepts the switch as a ``model_switch`` job
(:mod:`src.board.cards.answer_jobs`) and replies; a background worker types it and
settles the job on what the agent reports. It shares the terminal-screen
reader and the PTY typer with ``session_screen``, and its own
``_TERMINAL_GUARD_RULES`` row.
"""

from __future__ import annotations

import asyncio
import logging
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

from fastapi import APIRouter, HTTPException, Request

from app.webapp.route_pools import BOARD_FILES, SESSION_FILES, SESSION_HOST, run_on
from app.webapp.routers._helpers import audit_off_loop, maybe_json
from app.webapp.routers.board.board_spawn import read_live_sessions
from app.webapp.routers.sessions.session_screen import (
    _live_session,
    _PartialAnswer,
    _read_screen,
    _type_into_pty,
)
from app.webapp.routers.sessions.session_transcript import resolve_source
from src import audit
from src.board.cards import answer_jobs
from src.board.live.transcript import last_transcript_model, live_title_is_busy
from src.session_model import remember_switch, session_model_label
from src.session_view.conversation import model_switch
from src.session_view.reading.transcript_locate import claude_transcript_not_written
from src.session_view.screen import plan_picker, resume_picker
from src.webapp_config import WebappConfig

logger = logging.getLogger(__name__)

router = APIRouter()

# --- Switching the session's model from the Chat view's model chip --------
#
# The agent's own `/model` does the switch, for that session only
# (src.session_view.conversation.model_switch). For Claude Code the picker is read off the
# screen and the picked row taken with its session-only key; Claude then asks
# "Switch model?" once a conversation has history, and that Yes is pressed
# only while it names the model asked for. The switch counts only once the agent reports it: Claude's
# transcript line (its screen's line for a session with no transcript yet), Codex's window title.

# How long a switch waits for the agent to report the new model, and how often
# it looks. Claude re-reading a long conversation takes a few seconds.
_MODEL_CONFIRM_S = 10.0
_MODEL_POLL_S = 0.5
# The clock and wait both confirm loops run on, replaced together by the tests:
# a window measured in real time expires on a loaded box before the agent answers.
_clock = time.monotonic
_sleep = asyncio.sleep


def _claude_label(transcript: Any) -> Optional[str]:
    return session_model_label(
        {"agent": "claude", "transcript_model": last_transcript_model(transcript)}
    )



async def _type_switch(cfg: WebappConfig, sid: str, keys: List[Tuple[str, bool]], agent: str) -> None:
    """Type one step of a switch; a socket failure is a 502 saying how far it got."""
    try:
        await _type_into_pty(cfg.session_host_port, sid, keys)
    except _PartialAnswer as exc:
        await audit_off_loop(
            audit.session_log, sid, "model_switch", agent=agent, reason="error",
            sent=exc.sent, detail=exc.detail[:200],
        )
        logger.info("⚠️ model switch %s failed after %d writes: %s", sid[:8], exc.sent, exc.detail[:200])
        raise HTTPException(
            status_code=502,
            detail=_SWITCH_NOT_SENT if exc.sent == 0 else _SWITCH_PARTLY_SENT,
        ) from exc


def _refuse_busy_claude_screen(reason: Optional[str], lines: Optional[List[str]]) -> None:
    """409 when the screen can't be read, or something on it waits for an answer."""
    if reason is not None or lines is None:
        raise HTTPException(
            status_code=409, detail="Chat can't see the terminal's screen, so nothing was sent"
        )
    if plan_picker.parse_picker(lines) is not None:
        raise HTTPException(status_code=409, detail="The terminal is waiting on a plan: answer it first")
    if resume_picker.parse_resume_picker(lines):
        raise HTTPException(
            status_code=409, detail="The terminal is showing the resume picker: close it first"
        )
    if model_switch.dialog_showing(lines):
        raise HTTPException(
            status_code=409, detail="The terminal is already asking about a model switch: answer it there"
        )


async def _claude_switch_preflight(cfg: WebappConfig, sid: str, label: str) -> Optional[Path]:
    """Refuse (409) what a Claude switch can't start from, before anything is typed.

    Returns the transcript the switch is confirmed against, ``None`` when none
    is written yet."""
    transcript = await _claude_switch_transcript(cfg, sid)
    if transcript is not None and await run_on(SESSION_FILES, _claude_label, transcript) == label:
        return transcript  # already on it: nothing will be typed, so the screen can't refuse
    reason, _session, lines = await _read_screen(cfg, sid)
    _refuse_busy_claude_screen(reason, lines)
    return transcript


async def _switch_claude(
    cfg: WebappConfig, sid: str, keys: List[Tuple[str, bool]], label: str, transcript: Optional[Path]
) -> Tuple[str, bool, Optional[str]]:
    """``(outcome, confirmed_dialog, detail)`` for a Claude Code switch the
    preflight let through.

    A session with no transcript yet (no prompt sent) is switched the same way
    and confirmed from the screen instead."""
    if transcript is not None and await run_on(SESSION_FILES, _claude_label, transcript) == label:
        return "switched", False, None
    await _type_switch(cfg, sid, keys, "claude")
    picked = answered = False
    end = _clock() + _MODEL_CONFIRM_S
    while _clock() < end:
        if transcript is not None and await run_on(SESSION_FILES, _claude_label, transcript) == label:
            return "switched", answered, None
        if transcript is None or not answered:
            _r, _s, lines = await _read_screen(cfg, sid)
        if transcript is None and picked and model_switch.screen_reports_switch(lines or [], label):
            return "switched", answered, None
        if not answered:
            if not picked:
                try:
                    step = model_switch.picker_keys(lines or [], label)
                except model_switch.SwitchRefused as exc:
                    # Close the picker unpicked rather than leave it waiting.
                    await _type_switch(cfg, sid, [(model_switch.ESCAPE, False)], "claude")
                    return "unconfirmed", False, str(exc)
                if step:
                    await _type_switch(cfg, sid, step, "claude")
                    picked = True
            else:
                try:
                    confirm = model_switch.confirm_keys(lines or [], label)
                except model_switch.SwitchRefused as exc:
                    return "unconfirmed", False, str(exc)
                if confirm:
                    await _type_switch(cfg, sid, confirm, "claude")
                    answered = True
        await _sleep(_MODEL_POLL_S)
    if not picked:
        # The picker never opened: don't leave the typed command in the prompt.
        _r, _s, lines = await _read_screen(cfg, sid)
        clear = model_switch.stray_input_keys(lines or [])
        if clear:
            await _type_switch(cfg, sid, clear, "claude")
        detail = "Claude's model picker never opened: check the terminal"
    elif transcript is None:
        detail = (f"Chat found no transcript for this session yet, and the screen didn't show "
                  f"the switch to {label}: check the terminal")
    else:
        detail = f"Claude didn't report the switch to {label}: check the terminal"
    return "unconfirmed", answered, detail


async def _claude_switch_transcript(cfg: WebappConfig, sid: str) -> Optional[Path]:
    """The transcript a switch is confirmed against, ``None`` when none is
    written yet; 409 when there should be one and it can't be resolved."""
    reason, _flavor, transcript, _agent, why, _session = await resolve_source(sid, cfg)
    if transcript is None and not (reason == "no_transcript" and claude_transcript_not_written(why)):
        logger.info("⚠️ model switch %s refused: transcript unresolved (%s %s)", sid[:8], reason, why)
        raise HTTPException(
            status_code=409,
            detail="Chat can't read this session's transcript, so a switch couldn't be confirmed: "
                   "nothing was sent",
        )
    if transcript is None:
        logger.info("ℹ️ model switch %s: no transcript yet (%s), confirming from the screen", sid[:8], why)
    return transcript


async def _switch_codex(
    cfg: WebappConfig, sid: str, keys: List[Tuple[str, bool]], label: str, session: Dict[str, Any]
) -> Tuple[str, bool, Optional[str]]:
    """``(outcome, False, detail)`` for a Codex switch: it never asks, and its
    window title names the model it runs."""
    if session_model_label(session) == label:
        return "switched", False, None
    await _type_switch(cfg, sid, keys, "codex")
    end = _clock() + _MODEL_CONFIRM_S
    while _clock() < end:
        live, _error = await run_on(SESSION_HOST, read_live_sessions, cfg.session_host_port)
        now = next((s for s in live if str(s.get("session_id")) == str(sid)), None)
        if now is not None and session_model_label(now) == label:
            return "switched", False, None
        await _sleep(_MODEL_POLL_S)
    return "unconfirmed", False, f"Codex didn't report the switch to {label}: check the terminal"


# What an untyped or partly typed switch says (the 502 detail of _type_switch),
# which the worker tells apart: nothing typed is a failure, some typed may have landed.
_SWITCH_NOT_SENT = "Switch not sent: nothing reached the terminal"
_SWITCH_PARTLY_SENT = "Switch only partly sent: check the terminal"

# A switch's background task, held so it is not collected mid-run.
_SWITCH_TASKS: Set["asyncio.Task[None]"] = set()


@router.post("/api/claude-code/sessions/{sid}/model")
async def session_switch_model(sid: str, request: Request) -> Dict[str, Any]:
    """Switch a live session to another model (Tailscale + passkey).

    Body: ``{"model": str, "key": str}``: a catalog value the session's agent
    offers (``opus``, ``gpt-6-luna``) and the page's own job key. Refused
    before anything is typed or stored: an agent with no in-session switch or
    a detached session (409), a model the agent does not offer or a bad key
    (400), a session already switching (409), and for Claude a screen that
    can't be read or that waits on something else (409).

    Otherwise the switch is accepted at once as a ``model_switch`` job
    (:mod:`src.board.cards.answer_jobs`) and ``{"ok": True, "job": {...}}`` comes
    back in the ``received`` state; the worker types the switch, and the job
    ends ``done`` only once the agent reports the new model (Claude's
    transcript, or its screen while no transcript is written yet; Codex's
    window title), including when it already ran it and nothing was typed.
    Otherwise it ends ``unconfirmed`` with ``reason`` saying why, or
    ``failed`` when nothing reached the terminal. The session's row carries
    the job as ``model_switch`` while it is under way or unconfirmed.
    """
    cfg: WebappConfig = request.app.state.webapp_config
    body = await maybe_json(request)
    session = await _live_session(cfg, sid)
    agent = str(session.get("agent") or "claude").lower()
    value = body.get("model")
    try:
        key = answer_jobs.valid_key(body.get("key"))
        keys, label = model_switch.switch_keys(agent, value)
    except model_switch.SwitchRefused as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if str(session.get("kind") or "pty") == "remote":
        raise HTTPException(
            status_code=409,
            detail="Chat can't switch a detached session's model: use /model in the PC console",
        )
    transcript = None
    if agent == "claude":
        if live_title_is_busy(session.get("live_title")):
            # Typed now, /model would queue behind the turn and its dialog
            # would wait on the terminal after this switch has given up.
            raise HTTPException(
                status_code=409,
                detail="Claude is working: switch the model once it is back at the prompt",
            )
        transcript = await _claude_switch_preflight(cfg, sid, label)
    job = await run_on(BOARD_FILES, answer_jobs.accept_switch, {
        "key": key, "label": label,
        "payload": {"sid": sid, "agent": agent, "model": value},
    })
    if job["key"] != key:
        raise HTTPException(status_code=409, detail=f"Already switching to {job['label']}: wait for it")
    if job["state"] == answer_jobs.RECEIVED:
        _start_model_switch(cfg, key, session, keys, transcript)
    logger.info("⌨️ model switch %s to %s (%s): accepted", sid[:8], value, agent)
    return {"ok": True, "job": answer_jobs.public(job)}


def _start_model_switch(
    cfg: WebappConfig, key: str, session: Dict[str, Any],
    keys: List[Tuple[str, bool]], transcript: Optional[Path],
) -> None:
    """Run the accepted switch after the request has answered."""
    task = asyncio.get_running_loop().create_task(
        _run_model_switch(cfg, key, session, keys, transcript))
    _SWITCH_TASKS.add(task)
    task.add_done_callback(_SWITCH_TASKS.discard)


async def _run_model_switch(
    cfg: WebappConfig, key: str, session: Dict[str, Any],
    keys: List[Tuple[str, bool]], transcript: Optional[Path],
) -> None:
    """Type the accepted switch and settle its job on what the agent reported."""
    job = await run_on(BOARD_FILES, answer_jobs.claim, key, "switching")
    if job is None:
        return
    sid, agent, label = job["payload"]["sid"], job["payload"]["agent"], job["label"]
    state, reason, answered = answer_jobs.DONE, "", False
    try:
        if agent == "claude":
            outcome, answered, detail = await _switch_claude(cfg, sid, keys, label, transcript)
            if outcome == "switched":
                remember_switch(sid, label)
        else:
            outcome, answered, detail = await _switch_codex(cfg, sid, keys, label, session)
        if outcome != "switched":
            state, reason = answer_jobs.UNCONFIRMED, detail or "the agent did not report it"
    except HTTPException as exc:
        outcome = "failed" if exc.detail == _SWITCH_NOT_SENT else "unconfirmed"
        state = answer_jobs.FAILED if outcome == "failed" else answer_jobs.UNCONFIRMED
        reason = str(exc.detail)
    except Exception as exc:  # noqa: BLE001 — a crash must settle the job, not strand it running
        logger.exception("❌ model switch %s crashed", sid[:8])
        outcome, state, reason = "failed", answer_jobs.FAILED, f"unexpected error: {exc}"
    await run_on(BOARD_FILES, answer_jobs.update, key, state, reason=reason)
    await audit_off_loop(
        audit.session_log, sid, "model_switch", agent=agent, model=job["payload"]["model"],
        confirmed_dialog=answered, reason=outcome,
    )
    logger.info("⌨️ model switch %s to %s (%s): %s", sid[:8], job["payload"]["model"], agent, state)



"""A send into a session that may still be booting, confirmed by its turn.

A line typed while an agent is still booting (Remote Control handshake, first
paint) loses its submitting Enter and sits in the composer. The Board's launch
path already waits for readiness before it types
(:func:`app.webapp.routers.board.board_spawn._await_dispatch_ready` and friends);
:func:`send_when_ready` gives a plain send into a session the same wait, for
every agent, then checks the turn started: by the window title turning from
its idle glyph to the spinner, or, when no title says so, by output still
arriving two seconds later.

The text is written once. A submit the agent dropped is repeated bare, once,
never as a second copy of the text: a doubled steer can double-run a command.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any, Dict

from fastapi import HTTPException

from app.webapp.route_pools import SESSION_HOST, run_on
from app.webapp.routers.board import board_spawn
from src.board.live.transcript import live_title_is_busy, live_title_is_idle
from src.clients import session as session_client

logger = logging.getLogger(__name__)

# A session this young may not have its input box live yet. Past it the host's
# own settle-and-verify is the evidence, as for any steer.
BOOT_WINDOW_S = 90.0

# The wording the input route answers when the text is in the composer but the
# agent never began a turn on it.
NOT_STARTED = "not_started"

# Claude Code's title flips to its spinner within 0.3 s of a taken submit. The
# title is watched only as long as the output watch cannot answer anyway, so a
# title that never flips costs the send nothing.
TITLE_WATCH_S = 2.0
TITLE_POLL_S = 0.1

# Agents whose Remote Control card marks the end of the handshake.
_CARD_AGENTS = {"antigravity": True, "claude": False}


def _is_young(info: Dict[str, Any]) -> bool:
    started = info.get("started_at")
    return isinstance(started, (int, float)) and time.time() - started < BOOT_WINDOW_S


def _waits_for_card(info: Dict[str, Any]) -> bool:
    """Whether this session prints a Remote Control card before it takes input.

    agy always runs with Remote Control; claude only with the flag.
    """
    always = _CARD_AGENTS.get(str(info.get("agent") or ""))
    if always is None:
        return False
    return always or "--remote-control" in str(info.get("flags") or "").split()


async def _wait_until_ready(port: int, sid: str, info: Dict[str, Any]) -> None:
    """The Board's readiness waits; a failed wait is not a reason to drop the send.

    A dead or silent session answers the send itself with the truthful error,
    so the wait gives up quietly and lets the write say what is wrong.
    """
    began = time.monotonic()
    try:
        await board_spawn._await_dispatch_ready(port, sid)
        if _waits_for_card(info):
            await board_spawn._await_remote_card(sid, str(info.get("agent") or ""))
        await board_spawn._await_pty_quiescent(port, sid)
    except HTTPException as exc:
        logger.info("ℹ️ send to %s: readiness wait gave up (%s); sending anyway", sid[:8], exc.detail)
        return
    logger.info("ℹ️ send to %s waited %.1fs for the session to be ready", sid[:8], time.monotonic() - began)


async def send_when_ready(port: int, sid: str, text: str) -> Dict[str, Any]:
    """Send ``text`` with a submit and report the session-host's verdict, settled by the turn.

    A session younger than :data:`BOOT_WINDOW_S` is waited on first. When the
    host cannot vouch for the submit (anything but ``ok``/``deferred``) the
    turn is watched: started → ``reason: "ok"``; not started with the text
    still in the composer → one bare submit, then :data:`NOT_STARTED` if that
    fails too. Not started with nothing in the composer is left as the host's
    own verdict: a reply that ended within the watch looks the same.
    """
    info = await run_on(SESSION_HOST, session_client.get_session, port, sid)
    if _is_young(info):
        await _wait_until_ready(port, sid, info)
        info = await run_on(SESSION_HOST, session_client.get_session, port, sid)
    was_idle = live_title_is_idle(info.get("live_title"))
    sent_at = time.time()
    verdict = await run_on(SESSION_HOST, session_client.send_input, port, sid, text, True)
    verdict = verdict if isinstance(verdict, dict) else {}
    if verdict.get("reason") in ("ok", session_client.INPUT_DEFERRED):
        return verdict
    if await _turn_started(port, sid, sent_at, was_idle):
        return {**verdict, "reason": "ok", "turn_started": True}
    info = await run_on(SESSION_HOST, session_client.get_session, port, sid)
    if info.get("composer_dirty") is not True:
        return verdict
    logger.info("ℹ️ send to %s left its text in the composer; submitting once, bare", sid[:8])
    was_idle = live_title_is_idle(info.get("live_title"))
    sent_at = time.time()
    await run_on(SESSION_HOST, session_client.send_input, port, sid, "", True)
    if await _turn_started(port, sid, sent_at, was_idle):
        return {**verdict, "reason": "ok", "turn_started": True, "resubmitted": True}
    logger.info("ℹ️ send to %s: the turn still did not start after the bare submit", sid[:8])
    return {**verdict, "reason": NOT_STARTED, "composer_dirty": True, "resubmitted": True}


async def _turn_started(port: int, sid: str, sent_at: float, was_idle: bool) -> bool:
    """Whether the agent began a turn; a session that died answers False.

    ``was_idle`` is whether the title showed the idle glyph just before the
    submit. Without it a spinner may belong to a turn already running, so only
    the output watch is asked.
    """
    if was_idle and await _title_turned_busy(port, sid):
        logger.info("ℹ️ send to %s: turn start seen in %.2fs", sid[:8], time.time() - sent_at)
        return True
    try:
        started = await board_spawn._launch_turn_started(port, sid, sent_at)
    except HTTPException:
        return False
    logger.info("ℹ️ send to %s: no turn start in its title; the output watch says %s after %.1fs",
                sid[:8], "started" if started else "not started", time.time() - sent_at)
    return started


async def _title_turned_busy(port: int, sid: str) -> bool:
    """Whether the window title shows the spinner within :data:`TITLE_WATCH_S`."""
    deadline = time.monotonic() + TITLE_WATCH_S
    # request-budget-exempt: a bounded wait (at most TITLE_WATCH_S) inside one send request, never a background loop.
    while time.monotonic() < deadline:
        info = await run_on(SESSION_HOST, session_client.get_session, port, sid)
        if not info.get("alive"):
            return False
        if live_title_is_busy(info.get("live_title")):
            return True
        await asyncio.sleep(TITLE_POLL_S)
    return False

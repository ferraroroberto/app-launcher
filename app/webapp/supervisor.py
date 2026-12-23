"""The lifespan loop that supervises each moving part of a session.

Every :data:`TICK_SECONDS` it probes the session host, the hook relay and
each coding session that left the host without a clean end (when a sessions
state file is configured), folds the results through
:class:`src.supervisor.engine.Engine`, reads the channel bots'
plugin state from ``app.state.channel_heal``, publishes a chief mailbox event
per newly flagged part (:mod:`src.supervisor.incidents`) and keeps the
statuses on ``app.state.supervisor`` for the Board's PRs and jobs card.

The session host is never restarted from here: restarting it ends every live
session, so it is flagged with the command the owner runs. The hook relay is
flag-only too: its hooks start fresh on every event, so there is nothing to
restart, and its flag names no command. A dead coding session is flag-only as
well, because a dead process looks the same whether the owner typed ``/exit``
or it crashed: its flag carries a Restart that resumes the same conversation,
and the owner taps it.

Each change of state, restart and flag goes to ``launcher.slowreq`` (the tray
discards this process's ordinary log, that one is persisted to
``webapp/slow-requests.log``) and to the audit log.

Canonical instance and listener owner only, like ``channel_heal``: a
disposable gate webapp has its own session host and must never write the real
mailbox.
"""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Awaitable, Callable, Dict, List, Optional, Tuple

from app.webapp.route_pools import AUDIT, run_on
from src import audit
from src.board.cards.attention_state import AttentionState
from src.board.live.state import read_sessions_state
from src.clients import session as session_client
from src.request_timing import TimedExecutor
from src.supervisor import DOWN, OK, UNKNOWN, PartStatus, incidents, parts
from src.supervisor import sessions as session_parts
from src.supervisor.engine import Change, Engine, Part

breadcrumbs = logging.getLogger("launcher.slowreq")

TICK_SECONDS = 60.0
# Probes and the mailbox write block; their own thread keeps a slow probe off
# the loop's shared default pool.
_TICK_POOL = TimedExecutor("supervisor-tick", max_workers=1)


@dataclass
class Snapshot:
    """The last tick's statuses; ``read`` is False until a tick has run."""
    read: bool = False
    statuses: List[PartStatus] = field(default_factory=list)


def _session_host_part(cfg: Any) -> Part:
    port = cfg.session_host_port
    return Part(
        id=parts.SESSION_HOST_ID,
        label=parts.SESSION_HOST_LABEL,
        probe=lambda: parts.probe_session_host(port),
        restart=None,
        recover=parts.SESSION_HOST_RECOVER,
    )


def _hook_relay_part(cfg: Any) -> Part:
    port = cfg.session_host_port
    state_file = str(cfg.sessions_state_file)
    return Part(
        id=parts.HOOK_RELAY_ID,
        label=parts.HOOK_RELAY_LABEL,
        probe=lambda: parts.probe_hook_relay(
            state_file, lambda: session_client.list_sessions(port),
        ),
        restart=None,
    )


SESSION_LABEL_PREFIX = "Session "


def _gone_session_parts(
    cfg: Any, watch: session_parts.SessionWatch, inbox: Optional[Path], moment: float,
) -> Tuple[List[Part], bool]:
    """``(parts, readable)``: one flag-only part per remembered session that
    left the host. ``readable`` is False when the list or state file could not
    be read, so nothing was judged this tick."""
    state_file = str(cfg.sessions_state_file)
    state = read_sessions_state(Path(state_file))
    try:
        live: Optional[List[Dict[str, Any]]] = session_client.list_sessions(cfg.session_host_port)
    except Exception as exc:  # noqa: BLE001 — a host that cannot answer is not evidence
        breadcrumbs.info(f"ℹ️ supervisor session list not read ({type(exc).__name__})")
        live = None
    readable = live is not None and bool(state.get("available"))
    if readable:
        watch.observe(live or [], state["rows"], moment)
    return [
        Part(
            id=session_parts.part_id(sid),
            label=SESSION_LABEL_PREFIX + seen.name,
            probe=lambda seen=seen: session_parts.probe_gone(
                seen, state_file=state_file, inbox=inbox, watch=watch,
                list_readable=readable,
            ),
            restart=None,
        )
        for sid, seen in list(watch.gone.items())
    ], readable


def _log_change(change: Change) -> None:
    icon = {"state": "ℹ️", "restart": "🔁", "flag": "⚠️"}.get(change.kind, "ℹ️")
    breadcrumbs.info(f"{icon} supervisor {change.kind} {change.part_id}: {change.detail}")


def tick_once(
    cfg: Any, engine: Engine, heal_state: Any, inbox: Optional[Path],
    now: Optional[float] = None, watch: Optional[session_parts.SessionWatch] = None,
) -> Tuple[List[PartStatus], List[Change]]:
    """One pass: ``(statuses, changes)``. Blocking."""
    moment = time.time() if now is None else now
    owned = [_session_host_part(cfg)]
    sessions_read = False
    if getattr(cfg, "sessions_state_file", ""):
        owned.append(_hook_relay_part(cfg))
        if watch is not None:
            gone, sessions_read = _gone_session_parts(cfg, watch, inbox, moment)
            owned.extend(gone)
    statuses: List[PartStatus] = []
    changes: List[Change] = []
    for part in list(owned):
        probe = part.probe()
        if part.id.startswith(session_parts.PART_PREFIX) and probe.state == OK:
            # Ended on purpose or back: not an incident, nothing to log.
            if part.id in engine.records:
                engine.step(part, probe, moment)
            watch.forget(part.id[len(session_parts.PART_PREFIX):])
            owned.remove(part)
            continue
        for change in engine.step(part, probe, moment):
            _log_change(change)
            changes.append(change)
        statuses.append(PartStatus(
            id=part.id, label=part.label, state=probe.state, reason=probe.reason,
            flag=engine.flag(part.id), recover=part.recover,
            restart_session=(
                part.id[len(session_parts.PART_PREFIX):]
                if part.id.startswith(session_parts.PART_PREFIX) else ""
            ),
            sessions=probe.sessions,
        ))
    engine.forget_except([p.id for p in owned])
    channel = parts.channel_plugin_statuses(heal_state)
    statuses.extend(channel)
    seen = [p.id for p in owned]
    if sessions_read:
        # The list was read, so a session no longer remembered is known not to
        # be flagged: its open incident may close.
        seen.extend(k for k in incidents.read_open() if k.startswith(session_parts.PART_PREFIX))
    if heal_state is not None:
        # The heal loop is running, so a bot it no longer tracks is known not
        # to be flagged: its open incident may close.
        seen.extend(k for k in incidents.read_open() if k.startswith(parts.CHANNEL_PREFIX))
        seen.extend(s.id for s in channel)
    if inbox is not None:
        incidents.observe(statuses, seen, inbox, now=datetime.fromtimestamp(moment, timezone.utc))
    return statuses, changes


def board_cards(snapshot: Optional[Snapshot]) -> List[Dict[str, Any]]:
    """The PRs and jobs card rows: every part that is not ``ok``.

    A flagged part is ``failed`` and counts toward the Board's "N failing";
    one still inside its grace or restart is drawn but not counted.
    """
    if snapshot is None or not snapshot.read:
        return []
    cards: List[Dict[str, Any]] = []
    for s in snapshot.statuses:
        if s.state not in (DOWN, UNKNOWN):
            continue
        part_state = "flagged" if s.flag else s.state
        cards.append({
            "kind": "part",
            "part": s.id,
            "title": s.label,
            "part_state": part_state,
            "state": AttentionState.FAILED if s.flag else AttentionState.UNKNOWN,
            "reason": s.flag or s.reason,
            "recover": s.recover if s.flag else "",
        })
        if s.flag and s.restart_session:
            cards[-1]["restart"] = {
                "session_id": s.restart_session,
                "name": s.label.removeprefix(SESSION_LABEL_PREFIX),
            }
    return cards


def section(snapshot: Optional[Snapshot]) -> Dict[str, Any]:
    """Whether the supervisor has read its parts yet; ``available: false`` is
    unknown, never "all fine"."""
    if snapshot is None or not snapshot.read:
        return {"available": False, "parts": []}
    return {"available": True, "parts": [
        {"id": s.id, "label": s.label, "state": s.state, "flagged": bool(s.flag)}
        for s in snapshot.statuses
    ]}


def with_parts(payload: Dict[str, Any], app_state: Any, **extra: Any) -> Dict[str, Any]:
    """The Board payload plus ``extra``, with the supervisor's rows leading PRs
    and jobs and its ``supervisor`` section. They are read live, outside the
    Board's cached build; that payload is shared between polls, so it is
    copied, never changed."""
    snapshot = getattr(app_state, "supervisor", None)
    columns = dict(payload["columns"])
    columns["other"] = board_cards(snapshot) + list(columns.get("other") or [])
    return {**payload, **extra, "columns": columns, "supervisor": section(snapshot)}


async def tick_forever(
    app: Any, owns_listener: Callable[[int], Awaitable[bool]]
) -> None:
    """The lifespan loop; config is re-read every tick."""
    cfg = getattr(app.state, "webapp_config", None)
    port = getattr(cfg, "port", None)
    if not isinstance(port, int) or not await owns_listener(port):
        return
    snapshot = app.state.supervisor = Snapshot()
    engine = Engine()
    watch = app.state.session_watch = session_parts.SessionWatch()
    while True:
        try:
            cfg = getattr(app.state, "webapp_config", None)
            if cfg is not None:
                inbox = Path(cfg.chief_inbox_dir) if getattr(cfg, "chief_inbox_dir", "") else None
                statuses, changes = await asyncio.get_running_loop().run_in_executor(
                    _TICK_POOL, tick_once, cfg, engine,
                    getattr(app.state, "channel_heal", None), inbox, None, watch,
                )
                snapshot.statuses, snapshot.read = statuses, True
                for change in changes:
                    await run_on(AUDIT, audit.audit_event, "supervisor",
                                 action=change.kind, part=change.part_id, detail=change.detail)
        except Exception:  # noqa: BLE001 — never take the lifespan down
            breadcrumbs.exception("❌ supervisor tick failed")
        await asyncio.sleep(TICK_SECONDS)

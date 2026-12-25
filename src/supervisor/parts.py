"""The probes behind each supervised part.

* **Session host**: ``GET /healthz`` on its loopback port. A refused
  connection or an error answer is ``down``; a timeout is ``unknown``, since a
  host busy spawning a PTY answers late without being dead. It has no restart
  recipe here: restarting it ends every live session, so the owner runs
  :data:`SESSION_HOST_RECOVER` after reading the flag.
* **Channel plugin**: ``app.webapp.channel_heal`` already probes each running
  bot's plugin server, restarts it once and flags it. Its state is read, never
  acted on twice, so one bot is never restarted by two loops.
* **Hook relay**: the fleet hooks that write the sessions state file start
  fresh on every event, so there is no process to restart and the part is
  flag-only. See :func:`probe_hook_relay`.
"""

from __future__ import annotations

import os
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

import requests

from src.board.cards.card_status import WORKING
from src.board.live.sessions import state_row_for_session
from src.board.live.state import parse_iso, read_sessions_state
from src.board.live.transcript import (
    last_activity_at,
    live_title_is_busy,
    live_title_is_idle,
)
from src.chief.hook_state import missing_note
from src.clients import _loopback_http
from src.clients import session as session_client
from src.supervisor import DOWN, OK, UNKNOWN, PartStatus, Probe

SESSION_HOST_ID = "session-host"
SESSION_HOST_LABEL = "Session host"
SESSION_HOST_RECOVER = (
    r".venv\Scripts\python.exe -m src.launching.ps_script "
    r"scripts\restart-session-host.ps1 -Confirm"
)
CHANNEL_PREFIX = "channel-plugin:"
HOOK_RELAY_ID = "hook-relay"
HOOK_RELAY_LABEL = "Session hooks"
# Only these agents' hooks write the state file; a session of any other agent
# prints without ever touching it, so its output says nothing about the relay.
HOOK_AGENTS = frozenset({"claude", "codex"})
# A turn can run for many minutes with no hook event, so this long unchanged
# is only suspect once a session has also ended a turn the file never recorded.
HOOK_QUIET_SECONDS = 600.0
# The user line that opens a turn is stamped within moments of its hook row; a
# transcript whose newest conversation line is no later than this past the row's
# stamp holds no reply, so no turn ended after the row was written.
HOOK_TURN_GRACE_SECONDS = 5.0
HOOK_RELAY_HINT = "check the hook setup in fleet-config (docs/agents/cross-agent-parity.md)"
# A healthy host answers /healthz in milliseconds; a host past this is busy
# or wedged, which the probe cannot tell apart, so it reads as unknown.
_PROBE_TIMEOUT = 3.0


def probe_session_host(port: int) -> Probe:
    """The session host's state from one ``/healthz`` call. Blocking."""
    try:
        resp = _loopback_http.pooled_request(
            "GET", session_client.base_url(port) + "/healthz", timeout=_PROBE_TIMEOUT
        )
    except requests.Timeout:
        return Probe(UNKNOWN, f"no answer within {_PROBE_TIMEOUT:.0f}s")
    except requests.RequestException as exc:
        return Probe(DOWN, f"not reachable ({type(exc).__name__})")
    if resp.status_code != 200:
        return Probe(DOWN, f"answered HTTP {resp.status_code}")
    return Probe(OK, "answering")


def channel_plugin_statuses(heal_state: Any) -> List[PartStatus]:
    """One status per bot ``channel_heal`` is tracking, flagged or not.

    A bot it is not tracking is either healthy or not running, so it gets no
    row; ``None`` (the heal loop not started in this process) gives none.
    """
    if heal_state is None:
        return []
    out: List[PartStatus] = []
    tracked = set(heal_state.degraded_since) | set(heal_state.restarted_at) | set(heal_state.flagged)
    for profile_id in sorted(tracked):
        flag = heal_state.flagged.get(profile_id)
        if flag:
            reason = flag
        elif profile_id in heal_state.restarted_at:
            reason = "restarted once automatically; waiting for its plugin server"
        else:
            reason = "plugin server missing; restarted once if it stays missing"
        out.append(PartStatus(
            id=CHANNEL_PREFIX + profile_id,
            label=f"Channel bot {profile_id}: plugin server",
            state=DOWN,
            reason=reason,
            flag=flag,
        ))
    return out


def _state_file_changed_at(path: Path, state: Dict[str, Any]) -> Optional[float]:
    """When the file last changed: its mtime or its newest row, whichever is later."""
    stamps: List[float] = []
    try:
        stamps.append(os.stat(path).st_mtime)
    except OSError:
        pass
    parsed = parse_iso(state.get("updated_at"))
    if parsed is not None:
        stamps.append(parsed.timestamp())
    return max(stamps) if stamps else None


def _missed_turn_end(row: Dict[str, Any], stamp_epoch: float) -> bool:
    """Whether a turn can have ended after ``row`` was written.

    A row left ``working`` by a session that has had no turn since (a resumed or
    never-prompted one, or a turn interrupted at once, which fires no Stop) has
    nothing to record, so it is no evidence against the hooks. An unreadable
    transcript proves nothing, so it keeps the session counted.
    """
    last_turn = last_activity_at(row.get("transcript_path"))
    return last_turn is None or last_turn.timestamp() - stamp_epoch > HOOK_TURN_GRACE_SECONDS


def _named(sess: Dict[str, Any]) -> Dict[str, str]:
    """The identity a flag names a counted session by."""
    project = str(sess.get("project_dir") or "")
    return {
        "session_id": str(sess.get("session_id") or ""),
        "repo": Path(project).name if project else "",
        "label": str(sess.get("manual_title") or sess.get("name") or ""),
        "agent": str(sess.get("agent") or "claude").strip().lower(),
    }


def probe_hook_relay(
    state_file: str, list_sessions: Callable[[], List[Dict[str, Any]]],
    now: Optional[float] = None,
) -> Probe:
    """Whether the hooks still write the sessions state file. Blocking.

    The hooks write only at a turn boundary (prompt submitted, turn stopped,
    session ended), so a session printing inside one long turn leaves the file
    untouched by design and says nothing about the relay. The evidence is a
    boundary that should have been written: a live hook-capable session whose
    title is back on the idle glyph while its row still reads ``working`` past
    :data:`HOOK_QUIET_SECONDS`.

    ``down``: the file is unreadable, or such a session exists and no row in the
    file changed in that window (one interrupted turn fires no Stop, so a lone
    session is not enough while other rows are being written). ``ok``: a
    session's row agrees with its title. ``unknown``: the session list cannot be
    read, or no session shows a boundary either way, as when every one is
    mid-turn, or the state folder is absent (no fleet-config on this PC, so the
    relay was never set up and "down" would claim a break that never happened).
    """
    moment = time.time() if now is None else now
    path = Path(state_file)
    state = read_sessions_state(path)
    if not state.get("available"):
        absent = missing_note(path, folder_only=True)
        if absent:
            return Probe(UNKNOWN, absent)
        return Probe(DOWN, f"the sessions state file is unreadable; {HOOK_RELAY_HINT}")
    try:
        sessions = list_sessions()
    except Exception as exc:  # noqa: BLE001 — a host that cannot answer is not evidence
        return Probe(UNKNOWN, f"the session list could not be read ({type(exc).__name__})")
    rows = state["rows"]
    missed: List[Dict[str, str]] = []
    agreeing = 0
    for sess in sessions:
        if not sess.get("alive") or str(sess.get("agent") or "claude").strip().lower() not in HOOK_AGENTS:
            continue
        row = state_row_for_session(sessions, rows, str(sess.get("session_id")))
        if row is None:
            continue
        working = row.get("status") == WORKING
        if working and live_title_is_busy(sess.get("live_title")):
            agreeing += 1
        elif not live_title_is_idle(sess.get("live_title")):
            continue
        elif not working:
            agreeing += 1
        else:
            stamp = parse_iso(row.get("updated_at"))
            if (
                stamp is not None
                and moment - stamp.timestamp() > HOOK_QUIET_SECONDS
                and _missed_turn_end(row, stamp.timestamp())
            ):
                missed.append(_named(sess))
    if not missed:
        if agreeing:
            return Probe(OK, "session rows agree with what the sessions show")
        return Probe(UNKNOWN, "no live session shows a turn boundary yet")
    changed = _state_file_changed_at(path, state)
    if changed is not None and moment - changed <= HOOK_QUIET_SECONDS:
        return Probe(OK, "the state file keeps up; one idle session still reads working")
    quiet = "never changed" if changed is None else f"unchanged for {int((moment - changed) // 60)} min"
    names = ", ".join(
        f"{m['label'] or m['repo'] or m['session_id']} ({m['agent']})" for m in missed
    )
    return Probe(DOWN, (
        f"{len(missed)} live session(s) ended a turn the sessions state file never "
        f"recorded ({names}), and it {quiet}; {HOOK_RELAY_HINT}"
    ), sessions=tuple(missed))

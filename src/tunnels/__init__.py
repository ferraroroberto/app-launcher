"""The fleet's Cloudflare tunnels: which exist, whether each is up, and its switch.

Settings > Security lists every tunnel on this PC and turns each one on and
off. Every fleet app whose folder holds ``webapp/cloudflared.yml`` runs its
own cloudflared from its tray, off by default; the tray follows the app's
``webapp/tunnel_switch.json`` (``{"on": bool, "until": iso}``), so the
launcher's switch is a write to that file, never a process signal. The app
honours ``until`` too, so a tunnel closes on time even while the launcher is
down.

The launcher's own tunnel carries the voice connector and its tray opens it
on every boot: it is listed as always on and is never switched from here.

A state is read from the process list, never from the switch file: a tunnel
is ``on`` only when a cloudflared is running that tunnel's config, ``off``
when none is, and ``unknown`` when the process list could not be read in
full. A switch waits up to :data:`CONFIRM_SECONDS` for the process to match
and says whether it did.

Parts: :mod:`.catalog` (which tunnels, their live state), :mod:`.switch` (the
switch file), :mod:`.events` (the local log and each tunnel's cloudflared log).
"""

from __future__ import annotations

import logging
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, List, Optional

from src.tunnels import catalog, events, switch
from src.tunnels.catalog import Tunnel

logger = logging.getLogger(__name__)

#: How long a switch waits for the app's tray to start or stop cloudflared.
#: The trays check their switch every 5 s, and cloudflared starts in about a
#: second, so 20 s covers one missed beat and a slow start.
CONFIRM_SECONDS = 20.0
CONFIRM_POLL_SECONDS = 1.0
#: The auto-off choices are minutes, capped at a day: a tunnel is opened for
#: a session, never left open.
MIN_MINUTES = 5
MAX_MINUTES = 24 * 60
DEFAULT_MINUTES = 120

ACTOR_TIMER = "auto-off timer"


class TunnelError(Exception):
    """A switch request that cannot be carried out; ``status`` is its HTTP code."""

    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status


def _iso(moment: Optional[datetime]) -> Optional[str]:
    return moment.astimezone(timezone.utc).isoformat(timespec="seconds") if moment else None


def _view(t: Tunnel, live: catalog.LiveState, last: Optional[Dict[str, Any]], now: datetime) -> Dict[str, Any]:
    proc = live.find(t)
    if proc is not None:
        state, since = "on", _iso(datetime.fromtimestamp(proc.started, timezone.utc))
    elif live.complete:
        state, since = "off", None
    else:
        state, since = "unknown", None
    data = switch.read(t.switch_path)
    wanted = switch.wanted(data, now)
    until = data.get("until") if (data and wanted) else None
    if state == "off" and last and last.get("event") in ("off", "expired"):
        since = last.get("at")
    if t.always_on:
        by = "tray boot (always on)"
    elif last:
        by = last.get("actor")
    else:
        by = None
    return {
        "id": t.id,
        "name": t.name,
        "hostname": t.hostname,
        "always_on": t.always_on,
        "state": state,
        "since": since,
        "by": by,
        "switched_on": wanted,
        "until": until,
        "pid": proc.pid if proc else None,
    }


def describe(now: Optional[datetime] = None) -> Dict[str, Any]:
    """Every tunnel with its live state, for ``GET /api/security/tunnels``."""
    now = now or datetime.now(timezone.utc)
    tunnels = catalog.list_tunnels()
    live = catalog.live_state()
    last = events.last_by_tunnel()
    return {
        "tunnels": [_view(t, live, last.get(t.id), now) for t in tunnels],
        "process_list": "ok" if live.complete else "unknown",
        "default_minutes": DEFAULT_MINUTES,
    }


def _confirm(t: Tunnel, on: bool, sleep: Callable[[float], None]) -> str:
    """Wait for cloudflared to match ``on``: ``on`` / ``off`` once it does, else what was last seen."""
    deadline = time.monotonic() + CONFIRM_SECONDS
    while True:
        live = catalog.live_state()
        up = live.find(t) is not None
        if up == on and (up or live.complete):
            return "on" if up else "off"
        if time.monotonic() >= deadline:
            if up:
                return "on"
            return "off" if live.complete else "unknown"
        sleep(CONFIRM_POLL_SECONDS)


def set_switch(
    tunnel_id: str,
    on: bool,
    actor: str,
    minutes: Optional[int] = None,
    *,
    now: Optional[datetime] = None,
    sleep: Callable[[float], None] = time.sleep,
    notify: Optional[Callable[[Tunnel, str, str], None]] = None,
) -> Dict[str, Any]:
    """Switch one tunnel and wait for its process to follow.

    Returns ``{state, confirmed, until}``: ``confirmed`` is whether the live
    state matched the request within :data:`CONFIRM_SECONDS`.
    """
    t = catalog.find(tunnel_id)
    if t is None:
        raise TunnelError(404, f"no tunnel {tunnel_id!r}")
    if t.always_on:
        raise TunnelError(409, f"{t.name}'s tunnel is always on and is not switched from here")
    now = now or datetime.now(timezone.utc)
    until: Optional[str] = None
    if on:
        minutes = DEFAULT_MINUTES if minutes is None else int(minutes)
        if not MIN_MINUTES <= minutes <= MAX_MINUTES:
            raise TunnelError(400, f"auto-off must be {MIN_MINUTES} to {MAX_MINUTES} minutes")
        until = _iso(now + timedelta(minutes=minutes))
    switch.write(t.switch_path, on=on, until=until, actor=actor, now=now)
    events.record("on" if on else "off", t.id, actor, until=until, now=now)
    logger.info(f"ℹ️ tunnel {t.id} switched {'on' if on else 'off'} by {actor}" + (f" until {until}" if until else ""))
    if on and notify is not None:
        notify(t, actor, until or "")
    state = _confirm(t, on, sleep)
    confirmed = state == ("on" if on else "off")
    if not confirmed:
        logger.warning(f"⚠️ tunnel {t.id}: switched {'on' if on else 'off'} but its process reads {state}")
    return {"id": t.id, "state": state, "confirmed": confirmed, "until": until}


def expire_due(now: Optional[datetime] = None) -> List[str]:
    """Turn off every tunnel whose auto-off time has passed; returns their ids."""
    now = now or datetime.now(timezone.utc)
    closed: List[str] = []
    for t in catalog.list_tunnels():
        if t.always_on:
            continue
        data = switch.read(t.switch_path)
        if not data or data.get("on") is not True or switch.wanted(data, now):
            continue
        switch.write(t.switch_path, on=False, until=None, actor=ACTOR_TIMER, now=now)
        events.record("expired", t.id, ACTOR_TIMER, now=now)
        logger.info(f"ℹ️ tunnel {t.id}: auto-off time passed, switched off")
        closed.append(t.id)
    return closed

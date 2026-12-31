"""The tunnel log: every on, off and expiry, plus each tunnel's own cloudflared log.

:data:`LOG_FILE` is local JSON Lines, one event per line, appended and never
edited; events older than :data:`RETENTION_DAYS` are dropped by
:func:`prune`, which the expiry loop runs once a day. It holds tunnel ids,
times and who switched: no hostnames, no tokens.

A tunnel's cloudflared log is wherever its app's tray points ``--logfile``:
the apps on the switch contract use ``webapp/cloudflared.log``, and one keeps
its logs under ``data/logs/``. Only the tail is read.
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from src import runtime_files
from src.tunnels.catalog import Tunnel

logger = logging.getLogger(__name__)

PROJECT_ROOT = Path(__file__).resolve().parents[2]
LOG_FILE = PROJECT_ROOT / "webapp" / "tunnel_log.jsonl"
RETENTION_DAYS = 90
EVENTS = ("on", "off", "expired")
#: Relative to an app folder, in the order they are tried.
CLOUDFLARED_LOGS = (Path("webapp") / "cloudflared.log", Path("data") / "logs" / "cloudflared.log")
#: Enough of a cloudflared log for its last connections and errors.
TAIL_BYTES = 16 * 1024
TAIL_LINES = 80


def record(event: str, tunnel_id: str, actor: str, *, until: Optional[str] = None,
           now: Optional[datetime] = None) -> None:
    if event not in EVENTS:
        raise ValueError(f"unknown tunnel event {event!r}")
    at = (now or datetime.now(timezone.utc)).astimezone(timezone.utc).isoformat(timespec="seconds")
    line: Dict[str, Any] = {"at": at, "tunnel": tunnel_id, "event": event, "actor": actor}
    if until:
        line["until"] = until
    log = Path(LOG_FILE)
    runtime_files.make_dirs(log.parent)
    with runtime_files.open_for_write(log, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(line) + "\n")


def _read_all() -> List[Dict[str, Any]]:
    try:
        text = Path(LOG_FILE).read_text(encoding="utf-8")
    except FileNotFoundError:
        return []
    except OSError as exc:
        logger.warning(f"⚠️ tunnel log unreadable: {exc}")
        return []
    rows = []
    for raw in text.splitlines():
        try:
            row = json.loads(raw)
        except ValueError:
            continue
        if isinstance(row, dict) and row.get("event") in EVENTS:
            rows.append(row)
    return rows


def recent(limit: int = 200) -> List[Dict[str, Any]]:
    """The newest ``limit`` events, newest first."""
    return list(reversed(_read_all()))[:limit]


def last_by_tunnel() -> Dict[str, Dict[str, Any]]:
    last: Dict[str, Dict[str, Any]] = {}
    for row in _read_all():
        last[str(row.get("tunnel"))] = row
    return last


def prune(now: Optional[datetime] = None) -> int:
    """Drop events older than :data:`RETENTION_DAYS`; returns how many went."""
    cutoff = (now or datetime.now(timezone.utc)) - timedelta(days=RETENTION_DAYS)
    rows = _read_all()
    keep = []
    for row in rows:
        try:
            at = datetime.fromisoformat(str(row.get("at")))
        except ValueError:
            continue
        if at.tzinfo is not None and at >= cutoff:
            keep.append(row)
    dropped = len(rows) - len(keep)
    if dropped:
        log = Path(LOG_FILE)
        tmp = log.with_suffix(".jsonl.tmp")
        runtime_files.save_text(tmp, "".join(json.dumps(r) + "\n" for r in keep))
        runtime_files.replace(tmp, log)
        logger.info(f"ℹ️ tunnel log: dropped {dropped} event(s) older than {RETENTION_DAYS} days")
    return dropped


def cloudflared_tail(tunnel: Tunnel) -> Dict[str, Any]:
    """The last lines of the tunnel's cloudflared log; ``found`` is false when it has none."""
    for rel in CLOUDFLARED_LOGS:
        path = tunnel.project_dir / rel
        try:
            size = path.stat().st_size
            with path.open("rb") as fh:
                fh.seek(max(0, size - TAIL_BYTES))
                text = fh.read().decode("utf-8", errors="replace")
        except FileNotFoundError:
            continue
        except OSError as exc:
            logger.warning(f"⚠️ cloudflared log for {tunnel.id} unreadable: {exc}")
            return {"found": False, "lines": [], "error": "the log could not be read"}
        lines = text.splitlines()
        if size > TAIL_BYTES and lines:
            lines = lines[1:]  # the first line was cut mid-way by the seek
        return {"found": True, "lines": lines[-TAIL_LINES:]}
    return {"found": False, "lines": []}

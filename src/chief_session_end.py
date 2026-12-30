"""Publish a chief ``session-end`` event for a session that died without a hook.

A worker the fleet chief dispatched reports its end through its own ``Stop`` /
``SessionEnd`` hook, which writes an event into the chief's mailbox. A worker
killed too hard to run any hook leaves nothing. The session-host's reaper
already notices every dead session, so it calls :func:`publish_session_ends`
with the sessions it just dropped; each one the chief registry names gets one
``session-end`` event.

The mailbox contract is fleet-config's ``docs/chief-mailbox.md``: one file per
event, written to a temp file in the same directory (``.event.<random>.tmp``)
and ``os.replace``d to ``<published_ms>-<id>.json``, so a reader never sees a
partial ``.json``. Nothing is imported from fleet-config; the file format is the
whole interface.

"Could not tell" is not "not managed": an unreadable or malformed registry
logs an *undetermined* line and writes nothing. A missing registry file is a
determination (nothing was ever dispatched), and stays quiet.

One session ends once: every event file rings the chief, so a second
``session-end`` for a sid is not published. Two dot-prefixed marks in the inbox
carry that, and the doorbell counts neither (``chief-mailbox.md``, "Session-end
and stop marks"):

- ``.session-end-<sid>.stamp``: a ``session-end`` was published, by the worker's
  hook or by this reaper. It outlives the event file, so an acked event still
  counts. Present means skip; this module writes it after its own publish.
- ``.stopped-<sid>.stamp``: the chief stopped the session. Present means skip,
  also when it appears while the event is being written (the event is removed).

Presence as a regular file is the whole signal. A mark that cannot be checked
suppresses nothing: the event is published and the log says so, so an unexpected
death still wakes the chief.
"""

from __future__ import annotations

import json
import logging
import os
import secrets
import stat
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

from src import runtime_files
from src._json_io import read_text_held

logger = logging.getLogger(__name__)

EVENT_VERSION = 2
KIND_SESSION_END = "session-end"
SOURCE_REAPER = "reaper"
#: v1-compatible event name, so ``wait-event`` still names the event.
LEGACY_EVENT_NAME = "SessionEnd"
#: The mark names are shared with fleet-config's hook and ``chief_ops.py stop``.
SESSION_END_STAMP = ".session-end-{sid}.stamp"
STOPPED_STAMP = ".stopped-{sid}.stamp"


#: ``src.webapp_config.WEBAPP_CONFIG_PATH_ENV`` and ``DEFAULT_CONFIG_PATH``. Not
#: imported: ``webapp_config`` pulls in ``model_catalog``, so every edit to
#: either would mark the long-lived session-host stale. A test pins them equal.
CONFIG_PATH_ENV = "LAUNCHER_WEBAPP_CONFIG"
DEFAULT_CONFIG_PATH = Path(__file__).resolve().parent.parent / "config" / "webapp_config.json"

#: Mirror of ``WebappConfig.chief_managed_file`` / ``chief_inbox_dir`` defaults.
DEFAULT_STATE_DIR = Path.home() / ".claude" / "hooks" / "state"
REGISTRY_KEY = "chief_managed_file"
INBOX_KEY = "chief_inbox_dir"


def resolve_paths() -> Tuple[Path, Path]:
    """``(registry file, inbox dir)`` from ``webapp_config.json``, else the
    user-scope defaults. A missing, unreadable or non-object config file, or a
    key that is not a non-empty string, falls back to the default for that
    path: the defaults are the contract's own location."""
    config_path = Path(os.environ.get(CONFIG_PATH_ENV, "").strip() or DEFAULT_CONFIG_PATH)
    raw: Any = {}
    try:
        raw = json.loads(read_text_held(config_path, encoding="utf-8-sig"))
    except FileNotFoundError:
        pass
    except (OSError, ValueError) as exc:
        logger.warning(f"⚠️ chief session-end: {config_path} unreadable ({exc}); using default paths")
    if not isinstance(raw, dict):
        raw = {}

    def pick(key: str, default: Path) -> Path:
        value = raw.get(key)
        return Path(value) if isinstance(value, str) and value.strip() else default

    return (
        pick(REGISTRY_KEY, DEFAULT_STATE_DIR / "chief-managed.json"),
        pick(INBOX_KEY, DEFAULT_STATE_DIR / "chief-inbox"),
    )


def _read_registry(registry: Path) -> Optional[Dict[str, Any]]:
    """The chief-managed rows keyed by launcher sid.

    ``{}`` when the file is absent (a determination: nothing dispatched).
    ``None`` when it cannot be established: unreadable, not JSON, or not an
    object.
    """
    try:
        raw = read_text_held(registry, encoding="utf-8-sig")
    except FileNotFoundError:
        return {}
    except OSError as exc:
        logger.warning(f"⚠️ chief session-end undetermined: cannot read {registry} ({exc})")
        return None
    try:
        data = json.loads(raw)
    except ValueError as exc:
        logger.warning(f"⚠️ chief session-end undetermined: {registry} is not JSON ({exc})")
        return None
    if not isinstance(data, dict):
        logger.warning(f"⚠️ chief session-end undetermined: {registry} is not a JSON object")
        return None
    return data


def _number(value: Any) -> Optional[int]:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _event(sid: str, row: Dict[str, Any], agent: str, now: datetime) -> Dict[str, Any]:
    dispatch_id = row.get("dispatch_id")
    repo = row.get("repo")
    return {
        "v": EVENT_VERSION,
        "id": uuid.uuid4().hex,
        "kind": KIND_SESSION_END,
        "event": LEGACY_EVENT_NAME,
        "launcher_sid": sid,
        "repo": repo if isinstance(repo, str) else None,
        "number": _number(row.get("number")),
        "agent": agent,
        "ts": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "dispatch_id": dispatch_id if isinstance(dispatch_id, str) and dispatch_id else None,
        "excerpt": None,
        "excerpt_source": None,
        "excerpt_unavailable": "session died without running a hook",
        "source": SOURCE_REAPER,
    }


def publish(inbox: Path, event: Dict[str, Any], now_ms: Optional[int] = None) -> Path:
    """Write ``event`` into ``inbox`` atomically; returns the published path.

    The one atomic writer for the chief-mailbox wire format:
    ``src.chief_job_failed`` imports this instead of keeping its own copy.
    ``now_ms`` defaults to the current time; a caller that already pins a
    ``datetime`` (e.g. :func:`publish_session_ends`) passes it explicitly so
    every event from one reaper pass shares a timestamp.
    """
    runtime_files.make_dirs(inbox)
    published_ms = now_ms if now_ms is not None else int(datetime.now(timezone.utc).timestamp() * 1000)
    tmp = inbox / f".event.{secrets.token_hex(8)}.tmp"
    final = inbox / f"{published_ms}-{event['id']}.json"
    try:
        runtime_files.save_text(tmp, json.dumps(event, ensure_ascii=False))
        runtime_files.replace(tmp, final)
    except BaseException:
        try:
            # security-exempt: the temp file this call made in the app's own inbox
            tmp.unlink()
        except OSError:
            pass
        raise
    return final


def _marked(mark: Path) -> bool:
    """True only when ``mark`` is confirmed present; "could not tell" is False."""
    try:
        if stat.S_ISREG(mark.stat().st_mode):
            return True
        reason = "not a regular file"
    except FileNotFoundError:
        return False
    except OSError as exc:
        reason = type(exc).__name__
    logger.info(
        f"ℹ️ chief session-end dedupe not established: {mark.name} unreadable "
        f"({reason}), publishing"
    )
    return False


def _stamp_and_recheck(path: Path, sid: str) -> bool:
    """Stamp the event just published at ``path``; False when it was taken back.

    The stamp follows the publish, so a failed write never hides an end. The stop
    mark is read again because ``stop`` marks and then sweeps: a stop landing
    after the first read would otherwise leave this file to ring the chief.
    """
    inbox = path.parent
    try:
        runtime_files.save_text(inbox / SESSION_END_STAMP.format(sid=sid), "")
    except OSError as exc:
        logger.info(f"ℹ️ chief session-end stamp for {sid[:8]} not written ({exc})")
    if not _marked(inbox / STOPPED_STAMP.format(sid=sid)):
        return True
    try:
        path.unlink()
    except OSError as exc:  # claimed meanwhile, or held: the chief reads one event too many
        logger.info(f"ℹ️ chief session-end for {sid[:8]} not taken back ({exc})")
        return True
    logger.info(f"ℹ️ chief session-end for {sid[:8]} taken back: the chief stopped this session")
    return False


def publish_session_ends(
    sessions: Iterable[Any],
    *,
    registry: Path,
    inbox: Path,
    now: Optional[datetime] = None,
) -> List[Path]:
    """Publish one ``session-end`` event per reaped session the registry names.

    A sid with a session-end stamp or a stop mark in ``inbox`` gets none.
    Per-event write failures are logged and skipped; the reaper keeps running.
    Returns the published paths.
    """
    reaped = [s for s in sessions if getattr(s, "session_id", "")]
    if not reaped:
        return []
    rows = _read_registry(registry)
    if rows is None:
        sids = ", ".join(s.session_id[:8] for s in reaped)
        logger.warning(
            f"⚠️ chief session-end undetermined for {sids}: "
            f"registry unreadable, nothing published"
        )
        return []
    moment = now or datetime.now(timezone.utc)
    now_ms = int(moment.timestamp() * 1000)
    published: List[Path] = []
    for session in reaped:
        sid = session.session_id
        row = rows.get(sid)
        if row is None:
            continue
        if _marked(inbox / STOPPED_STAMP.format(sid=sid)):
            logger.info(f"ℹ️ chief session-end for {sid[:8]} skipped: the chief stopped it")
            continue
        if _marked(inbox / SESSION_END_STAMP.format(sid=sid)):
            logger.info(f"ℹ️ chief session-end for {sid[:8]} skipped: already published")
            continue
        event = _event(
            sid, row if isinstance(row, dict) else {}, getattr(session, "agent", ""), moment
        )
        try:
            path = publish(inbox, event, now_ms)
        except OSError as exc:
            logger.warning(f"❌ chief session-end for {sid[:8]} not published: {exc}")
            continue
        if not _stamp_and_recheck(path, sid):
            continue
        published.append(path)
        logger.info(
            f"✅ chief session-end published for {sid[:8]} ({event['repo']}#{event['number']})"
        )
    return published

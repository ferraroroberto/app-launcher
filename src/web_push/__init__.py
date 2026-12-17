"""Web push for the installed Board app: subscriptions, switches, quiet hours, delivery.

Two files, both gitignored and both in ``.fleet.toml`` ``[install.migrate]``:

* :data:`CONFIG_FILE` (``config/web_push.json``): this install's VAPID key pair
  and every subscribed device, each with its own switch per kind and its own
  quiet hours. The key pair is made on first use, so nothing secret is
  committed and a fresh install never shares one.
* :data:`STATE_FILE` (``webapp/web-push-state.json``): the event keys already
  sent, so each event notifies once across restarts and processes (a Job's
  executor sends from its own process), and the notifications held through
  quiet hours.

:func:`notify` is the one entry point. It sends only from the canonical
instance (:func:`src.instance_role.canonical_instance`), so a worktree or the
gate's disposable webapp never reaches a phone even with the real config
copied in. Every failure is logged and swallowed: a push is best-effort and
never blocks the caller. A subscription the push service reports gone (404 or
410) is dropped. The text goes to a lock screen, so callers pass titles and
one-line summaries, never tokens or output.
"""

from __future__ import annotations

import json
import logging
import urllib.error
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone
from datetime import time as dtime
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional, Tuple
from urllib.parse import urlsplit

from src import instance_role, runtime_files
from src._json_io import atomic_write_json, file_lock, read_json_or
from src.web_push import crypto

logger = logging.getLogger(__name__)

PROJECT_ROOT = Path(__file__).resolve().parents[2]
# Module-level so tests redirect them at a tmp_path (tests/conftest.py).
CONFIG_FILE = PROJECT_ROOT / "config" / "web_push.json"
STATE_FILE = PROJECT_ROOT / "webapp" / "web-push-state.json"

KIND_CHIEF_QUESTION = "chief_question"
KIND_NEEDS_YOU = "session_needs_you"
KIND_FAILED = "job_failed"
KIND_LANE_MERGED = "lane_merged"
KIND_TUNNEL_ON = "tunnel_on"

#: Each kind's default for a device that just subscribed: Lane merged is off
#: because it is news, not a call to act.
KIND_DEFAULTS: Dict[str, bool] = {
    KIND_CHIEF_QUESTION: True,
    KIND_NEEDS_YOU: True,
    KIND_FAILED: True,
    KIND_LANE_MERGED: False,
    # A public endpoint just opened: on, so a switch nobody expected is seen.
    KIND_TUNNEL_ON: True,
}
QUIET_DEFAULT = {"on": True, "start": "23:00", "end": "06:30"}

#: Enough event keys to cover far more events than arrive between two prunes.
MAX_SENT_KEYS = 500
#: A device that has been asleep all night gets at most this many held pushes.
MAX_HELD = 30
#: A push nobody saw within a day is stale news; the service may drop it.
TTL_SECONDS = 24 * 3600
_SEND_TIMEOUT_SECONDS = 10
_TITLE_MAX = 80
_BODY_MAX = 180
_GONE = (404, 410)

Transport = Callable[[str, Dict[str, str], bytes], int]


class SubscriptionError(ValueError):
    """A subscription the browser sent that cannot be stored."""


@dataclass(frozen=True)
class Push:
    """One notification as it is sent and as it is held."""

    kind: str
    key: str
    title: str
    body: str
    url: str

    def payload(self) -> bytes:
        return json.dumps({
            "title": self.title, "body": self.body, "url": self.url,
            "tag": self.key, "kind": self.kind,
        }).encode("utf-8")


def _clip(text: str, limit: int) -> str:
    line = " ".join(str(text or "").split())
    return line if len(line) <= limit else line[: limit - 1].rstrip() + "…"


def _lock(path: Path) -> Path:
    return path.with_name(path.name + ".lock")


# --- the config file: keys and subscriptions -------------------------------

def _read_config() -> Dict[str, Any]:
    raw = read_json_or(Path(CONFIG_FILE), {}, "web push config", expect=dict)
    subs = [s for s in raw.get("subscriptions") or [] if isinstance(s, dict) and s.get("endpoint")]
    vapid = raw.get("vapid") if isinstance(raw.get("vapid"), dict) else {}
    return {"vapid": vapid, "subscriptions": subs}


def _write_config(cfg: Dict[str, Any]) -> None:
    target = Path(CONFIG_FILE)
    runtime_files.make_dirs(target.parent)
    atomic_write_json(target, cfg)


def public_key() -> str:
    """The install's VAPID public key, made (and saved) on first use."""
    vapid = _read_config()["vapid"]
    if vapid.get("public") and vapid.get("private_pem"):
        return str(vapid["public"])
    with file_lock(_lock(Path(CONFIG_FILE)), label="web push config"):
        cfg = _read_config()
        if not (cfg["vapid"].get("public") and cfg["vapid"].get("private_pem")):
            pem, public = crypto.generate_vapid()
            cfg["vapid"] = {"private_pem": pem, "public": public}
            _write_config(cfg)
            logger.info("✅ web push: VAPID key pair made for this install")
        return str(cfg["vapid"]["public"])


def _prefs(sub: Mapping[str, Any]) -> Dict[str, Any]:
    kinds = sub.get("kinds") if isinstance(sub.get("kinds"), dict) else {}
    quiet = sub.get("quiet") if isinstance(sub.get("quiet"), dict) else {}
    urgent = sub.get("urgent") if isinstance(sub.get("urgent"), list) else []
    return {
        "kinds": {k: kinds.get(k, d) is True for k, d in KIND_DEFAULTS.items()},
        "quiet": {
            "on": quiet.get("on", QUIET_DEFAULT["on"]) is True,
            "start": _hhmm(quiet.get("start")) or QUIET_DEFAULT["start"],
            "end": _hhmm(quiet.get("end")) or QUIET_DEFAULT["end"],
        },
        "urgent": [k for k in urgent if k in KIND_DEFAULTS],
    }


def _hhmm(raw: Any) -> str:
    try:
        return dtime.fromisoformat(str(raw)).strftime("%H:%M") if raw else ""
    except ValueError:
        return ""


def _validated(subscription: Any) -> Dict[str, Any]:
    if not isinstance(subscription, dict):
        raise SubscriptionError("subscription must be an object")
    endpoint = str(subscription.get("endpoint") or "")
    keys = subscription.get("keys") if isinstance(subscription.get("keys"), dict) else {}
    if urlsplit(endpoint).scheme != "https":
        raise SubscriptionError("subscription endpoint must be an https URL")
    p256dh, auth = str(keys.get("p256dh") or ""), str(keys.get("auth") or "")
    try:
        if len(crypto.b64url_decode(p256dh)) != 65 or len(crypto.b64url_decode(auth)) < 16:
            raise SubscriptionError("subscription keys have the wrong length")
    except (ValueError, TypeError) as exc:
        raise SubscriptionError("subscription keys are not base64url") from exc
    return {"endpoint": endpoint, "keys": {"p256dh": p256dh, "auth": auth}}


def device_view(endpoint: str) -> Optional[Dict[str, Any]]:
    """The switches of the device subscribed at ``endpoint``; ``None`` when none is."""
    for sub in _read_config()["subscriptions"]:
        if sub["endpoint"] == endpoint:
            return _prefs(sub)
    return None


def subscribe(subscription: Any, now: Optional[datetime] = None) -> Dict[str, Any]:
    """Store (or refresh) one device; a returning device keeps its switches."""
    clean = _validated(subscription)
    public_key()
    with file_lock(_lock(Path(CONFIG_FILE)), label="web push config"):
        cfg = _read_config()
        kept = next((s for s in cfg["subscriptions"] if s["endpoint"] == clean["endpoint"]), None)
        prefs = _prefs(kept or {})
        others = [s for s in cfg["subscriptions"] if s["endpoint"] != clean["endpoint"]]
        stamp = (now or datetime.now(timezone.utc)).isoformat(timespec="seconds")
        cfg["subscriptions"] = others + [{**clean, **prefs, "created_at": (kept or {}).get("created_at") or stamp}]
        _write_config(cfg)
    logger.info("✅ web push: device subscribed (%s, %d on file)",
                urlsplit(clean["endpoint"]).netloc, len(cfg["subscriptions"]))
    return prefs


def unsubscribe(endpoint: str) -> bool:
    """Forget the device at ``endpoint``; ``False`` when it was not on file."""
    with file_lock(_lock(Path(CONFIG_FILE)), label="web push config"):
        cfg = _read_config()
        kept = [s for s in cfg["subscriptions"] if s["endpoint"] != endpoint]
        if len(kept) == len(cfg["subscriptions"]):
            return False
        cfg["subscriptions"] = kept
        _write_config(cfg)
    logger.info("ℹ️ web push: device unsubscribed (%s)", urlsplit(endpoint).netloc)
    return True


def update_prefs(endpoint: str, changes: Mapping[str, Any]) -> Optional[Dict[str, Any]]:
    """Apply ``kinds`` / ``quiet`` / ``urgent`` changes to one device; ``None`` when not on file."""
    with file_lock(_lock(Path(CONFIG_FILE)), label="web push config"):
        cfg = _read_config()
        sub = next((s for s in cfg["subscriptions"] if s["endpoint"] == endpoint), None)
        if sub is None:
            return None
        prefs = _prefs(sub)
        for kind, on in (changes.get("kinds") or {}).items():
            if kind in KIND_DEFAULTS and isinstance(on, bool):
                prefs["kinds"][kind] = on
        quiet = changes.get("quiet") or {}
        if isinstance(quiet.get("on"), bool):
            prefs["quiet"]["on"] = quiet["on"]
        for edge in ("start", "end"):
            if _hhmm(quiet.get(edge)):
                prefs["quiet"][edge] = _hhmm(quiet.get(edge))
        if isinstance(changes.get("urgent"), list):
            prefs["urgent"] = [k for k in changes["urgent"] if k in KIND_DEFAULTS]
        sub.update(prefs)
        _write_config(cfg)
    return prefs


def subscribers_for(kind: str) -> int:
    """How many devices have ``kind`` switched on; the watchers' cheap gate."""
    return sum(1 for s in _read_config()["subscriptions"] if _prefs(s)["kinds"].get(kind))


# --- quiet hours ------------------------------------------------------------

def in_quiet(quiet: Mapping[str, Any], local_now: datetime) -> bool:
    """Whether ``local_now`` falls in the window; a window past midnight wraps."""
    if not quiet.get("on"):
        return False
    start = dtime.fromisoformat(quiet["start"])
    end = dtime.fromisoformat(quiet["end"])
    moment = local_now.time()
    if start == end:
        return False
    if start < end:
        return start <= moment < end
    return moment >= start or moment < end


# --- delivery ---------------------------------------------------------------

def _post(endpoint: str, headers: Dict[str, str], body: bytes) -> int:
    """POST one encrypted push; returns the HTTP status (an error status included)."""
    if urlsplit(endpoint).scheme != "https":
        raise ValueError("a push endpoint must be an https URL")
    request = urllib.request.Request(endpoint, data=body, headers=headers, method="POST")  # noqa: S310 — https checked above
    try:
        with urllib.request.urlopen(request, timeout=_SEND_TIMEOUT_SECONDS) as response:  # noqa: S310 — https checked above
            return int(response.status)
    except urllib.error.HTTPError as exc:
        return int(exc.code)


def _send(sub: Mapping[str, Any], push: Push, vapid: Mapping[str, Any], transport: Transport) -> str:
    """Send one push to one device: ``sent``, ``gone`` or ``failed``."""
    host = urlsplit(sub["endpoint"]).netloc
    try:
        body = crypto.encrypt(push.payload(), sub["keys"]["p256dh"], sub["keys"]["auth"])
        headers = {
            "Authorization": crypto.vapid_header(sub["endpoint"], vapid["private_pem"], vapid["public"]),
            "Content-Encoding": "aes128gcm",
            "Content-Type": "application/octet-stream",
            "TTL": str(TTL_SECONDS),
            "Urgency": "high" if push.kind in (KIND_CHIEF_QUESTION, KIND_NEEDS_YOU) else "normal",
        }
        status = transport(sub["endpoint"], headers, body)
    except Exception as exc:  # noqa: BLE001 — a push is best-effort, logged
        logger.warning("⚠️ web push %s to %s not sent: %s", push.kind, host, exc.__class__.__name__)
        return "failed"
    if status in _GONE:
        logger.info("ℹ️ web push: %s says the subscription is gone (%d); dropping it", host, status)
        return "gone"
    if not 200 <= status < 300:
        logger.warning("⚠️ web push %s to %s refused with HTTP %d", push.kind, host, status)
        return "failed"
    logger.info("✅ web push %s sent to %s", push.kind, host)
    return "sent"


def _read_state() -> Dict[str, Any]:
    raw = read_json_or(Path(STATE_FILE), {}, "web push state", expect=dict)
    sent = [k for k in raw.get("sent") or [] if isinstance(k, str)]
    held = [h for h in raw.get("held") or [] if isinstance(h, dict) and h.get("endpoint")]
    return {"sent": sent[-MAX_SENT_KEYS:], "held": held[-MAX_HELD * 4:]}


def _write_state(state: Dict[str, Any]) -> None:
    target = Path(STATE_FILE)
    runtime_files.make_dirs(target.parent)
    atomic_write_json(target, state)


def _drop_gone(endpoints: List[str]) -> None:
    for endpoint in endpoints:
        unsubscribe(endpoint)


def _may_send(kind: str) -> bool:
    canonical, reason = instance_role.canonical_instance()
    if not canonical:
        logger.info("ℹ️ web push %s skipped: non-canonical instance (%s)", kind, reason)
    return canonical


def notify(
    kind: str,
    key: str,
    title: str,
    body: str,
    url: str = "/",
    *,
    local_now: Optional[datetime] = None,
    transport: Optional[Transport] = None,
) -> int:
    """Send one event to every device that has ``kind`` on; returns how many it reached.

    ``key`` names the event: a key already sent is skipped, so a caller may
    report the same event twice. A device inside its quiet hours holds the
    push (unless it marked ``kind`` urgent) for :func:`flush_held`.
    """
    try:
        if kind not in KIND_DEFAULTS:
            raise ValueError(f"unknown web push kind {kind!r}")
        cfg = _read_config()
        targets = [s for s in cfg["subscriptions"] if _prefs(s)["kinds"].get(kind)]
        if not targets or not _may_send(kind):
            return 0
        push = Push(kind, f"{kind}:{key}", _clip(title, _TITLE_MAX), _clip(body, _BODY_MAX), url or "/")
        moment = local_now or datetime.now()
        now_iso = datetime.now(timezone.utc).isoformat(timespec="seconds")
        with file_lock(_lock(Path(STATE_FILE)), label="web push state"):
            state = _read_state()
            if push.key in state["sent"]:
                return 0
            state["sent"] = (state["sent"] + [push.key])[-MAX_SENT_KEYS:]
            due: List[Dict[str, Any]] = []
            for sub in targets:
                prefs = _prefs(sub)
                if in_quiet(prefs["quiet"], moment) and kind not in prefs["urgent"]:
                    state["held"].append({**push.__dict__, "endpoint": sub["endpoint"], "held_at": now_iso})
                    logger.info("ℹ️ web push %s held for quiet hours", kind)
                else:
                    due.append(sub)
            _write_state(state)
        return _deliver([(sub, push) for sub in due], cfg["vapid"], transport or _post)
    except Exception as exc:  # noqa: BLE001 — never block the caller
        logger.warning("⚠️ web push %s not sent: %s", kind, exc)
        return 0


def _deliver(pairs: List[Tuple[Mapping[str, Any], Push]], vapid: Mapping[str, Any], transport: Transport) -> int:
    sent, gone = 0, []
    for sub, push in pairs:
        outcome = _send(sub, push, vapid, transport)
        sent += outcome == "sent"
        if outcome == "gone":
            gone.append(sub["endpoint"])
    _drop_gone(sorted(set(gone)))
    return sent


def flush_held(*, local_now: Optional[datetime] = None, transport: Optional[Transport] = None) -> int:
    """Deliver the held pushes of every device whose quiet hours are over."""
    try:
        if not Path(STATE_FILE).exists() or not _read_state()["held"]:
            return 0
        if not _may_send("held"):
            return 0
        cfg = _read_config()
        subs = {s["endpoint"]: s for s in cfg["subscriptions"]}
        moment = local_now or datetime.now()
        with file_lock(_lock(Path(STATE_FILE)), label="web push state"):
            state = _read_state()
            due: List[Tuple[Mapping[str, Any], Push]] = []
            kept: List[Dict[str, Any]] = []
            for item in state["held"]:
                sub = subs.get(item["endpoint"])
                if sub is None or not _prefs(sub)["kinds"].get(item.get("kind")):
                    continue  # the device left, or switched the kind off meanwhile
                if in_quiet(_prefs(sub)["quiet"], moment):
                    kept.append(item)
                    continue
                due.append((sub, Push(item["kind"], item["key"], item["title"], item["body"], item["url"])))
            state["held"] = kept
            _write_state(state)
        if due:
            logger.info("ℹ️ web push: quiet hours over, delivering %d held", len(due))
        return _deliver(due[-MAX_HELD:], cfg["vapid"], transport or _post)
    except Exception as exc:  # noqa: BLE001 — a background flush, logged
        logger.warning("⚠️ web push held delivery failed: %s", exc)
        return 0

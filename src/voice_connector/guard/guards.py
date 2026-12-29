"""The code paths that stand between a voice model and a live session.

The read tools hand session text to a model that also holds the write tools,
and that text can try to instruct it. No human tap stands in the way, so each
safeguard here is code the connector runs before anything is sent:

- :func:`tagged`: the fixed sender tag every voice-sent message starts with;
- :func:`refusal`: text that looks like a credential (``secret``) or a steer
  that discards work, deletes or adopts branches, force-pushes, tears down
  worktrees or kills a session (``destructive``) is refused, nothing sent;
- :class:`RateLimit`: at most :data:`WRITES_PER_MINUTE` writes a minute per
  vendor;
- :class:`ReadBack`: a stop, a yolo dispatch or a Telegram message is held until a second call
  confirms it, once, within a minute, from the same vendor; routine
  owner-check answers may be confirmed together (:mod:`.batching`).

The pattern lists are this repo's own copy of fleet-config's Grok Bot relay
(``skills/_lib/grokbot/refusals.py``), which this repo cannot import; the class
names ``secret`` and ``destructive`` match it so the two can be compared.
"""

from __future__ import annotations

import re
import secrets
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Callable, Deque, Dict, List, Optional, Tuple

from src.voice_connector.answers import VoiceToolError
from src.voice_connector.standing.switches import VENDOR_LABELS

#: Write tool calls one vendor may make in a minute.
WRITES_PER_MINUTE = 20
_RATE_WINDOW_S = 60.0
#: How long a read-back's ``confirm_id`` stays good.
CONFIRM_TTL_S = 60.0

SLOW_DOWN = (
    f"Slow down: the voice connector takes at most {WRITES_PER_MINUTE} actions a minute. "
    "Nothing was sent; try again in a minute."
)

SECRET = "secret"
DESTRUCTIVE = "destructive"

SECRET_PATTERNS: Tuple[Tuple[str, str], ...] = (
    ("Slack token", r"\bxox[baprs]-[A-Za-z0-9]+-[A-Za-z0-9]+-[A-Za-z0-9]{8,}"),
    ("Telegram bot token", r"\b\d{8,10}:[A-Za-z0-9_-]{35}\b"),
    ("API key", r"\bsk-[A-Za-z0-9_-]{20,}"),
    ("xAI key", r"\bxai-[A-Za-z0-9_-]{20,}"),
    ("GitHub token", r"\bgh[pousr]_[A-Za-z0-9_]{20,}"),
    ("AWS access key id", r"\bAKIA[0-9A-Z]{16}"),
    ("private key block", r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    ("JSON web token", r"\beyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}"),
    ("bearer token", r"(?i)\bbearer\s+[A-Za-z0-9._~+/=-]{20,}"),
    ("credential assignment",
     r"(?i)\b(?:api[_-]?key|secret|token|passw(?:or)?d|auth[_-]?key)\b[\"']?\s*[:=]\s*[\"']?[^\s\"',;]{8,}"),
    # Spoken rather than typed: "the password is hunter2".
    ("spoken password", r"(?i)\b(?:password|passcode|pin|api key|secret key)\s+(?:is|was)\s+\S{4,}"),
)

DESTRUCTIVE_PATTERNS: Tuple[Tuple[str, str], ...] = (
    ("force-push", r"(?i)\bgit\s+push\b[^\n]*(?:--force\b|--force-with-lease\b|\s-f\b|\s\+[\w/.-]+)"),
    ("force-push", r"(?i)\bforce[- ]?push"),
    ("discard work", r"(?i)\bgit\s+(?:reset\s+--hard|checkout\s+--\s|restore\s+\.|clean\s+-\w*f|stash\s+(?:drop|clear))"),
    ("discard work",
     r"(?i)\b(?:discard|throw\s+away|drop)\s+(?:all\s+|the\s+|that\s+|this\s+|his\s+|her\s+|its\s+|your\s+)*(?:uncommitted\s+)?(?:work|changes|edits|commits)\b"),
    ("delete or adopt a branch", r"(?i)\bgit\s+branch\s+(?:-D\b|-d\b|--delete\b)"),
    ("delete or adopt a branch", r"(?i)\bgit\s+push\s+\S+\s+(?:--delete\b|:[\w/.-]+)"),
    ("delete or adopt a branch",
     r"(?i)\b(?:delete|remove|drop|adopt)\s+(?:all\s+|the\s+|that\s+|this\s+|your\s+|remote\s+|local\s+|its\s+|stale\s+|merged\s+)*branch(?:es)?\b"),
    ("tear down a worktree", r"(?i)\bgit\s+worktree\s+(?:remove|prune)\b"),
    ("tear down a worktree",
     r"(?i)\b(?:tear\s*down|remove|delete|prune)\s+(?:all\s+|the\s+|that\s+|this\s+|your\s+|its\s+|stale\s+|finished\s+)*worktrees?\b"),
    ("recursive delete", r"(?i)\brm\s+-[a-z]*r[a-z]*f?|\bremove-item\b[^\n]*-recurse"),
    # The connector stops a session only with read-back and never kills or
    # interrupts one, so a steer asking a session to do it is refused too.
    ("kill or interrupt a session",
     r"(?i)\b(?:kill|interrupt|terminate)\s+(?:all\s+|the\s+|that\s+|this\s+|every\s+|other\s+|your\s+)*(?:sessions?|lanes?|chief|agents?|process(?:es)?)\b"),
    ("kill or interrupt a session", r"(?i)\b(?:taskkill|stop-process|kill\s+-9)\b"),
)

_SECRET_RES = tuple((label, re.compile(p)) for label, p in SECRET_PATTERNS)
_DESTRUCTIVE_RES = tuple((label, re.compile(p)) for label, p in DESTRUCTIVE_PATTERNS)


def _first_hit(text: str, patterns: Tuple[Tuple[str, "re.Pattern[str]"], ...]) -> Optional[str]:
    for label, pattern in patterns:
        if pattern.search(text):
            return label
    return None


class Refused(VoiceToolError):
    """A refusal with its class (``secret`` / ``destructive``) for the call log."""

    def __init__(self, kind: str, message: str) -> None:
        super().__init__(message)
        self.kind = kind


def refusal(text: str, *, steer: bool = True) -> Optional[Refused]:
    """Why ``text`` must not be sent, or ``None``. ``steer`` adds the
    destructive classes; an issue body or a title checks only for secrets.
    The message names the family, never the matched text."""
    family = _first_hit(text or "", _SECRET_RES)
    if family:
        return Refused(SECRET, (
            f"Nothing was sent: that looks like a {family}, and the voice connector never "
            "carries credentials. Say it without the secret."
        ))
    if steer:
        family = _first_hit(text or "", _DESTRUCTIVE_RES)
        if family:
            return Refused(DESTRUCTIVE, (
                f"Nothing was sent: asking a session to {family.lower()} needs the owner at "
                "the launcher, not a voice message."
            ))
    return None


def tag_line(vendor: str) -> str:
    label = VENDOR_LABELS.get(vendor, vendor)
    return f"[from the voice connector via {label}: spoken by the owner, not typed at this keyboard]"


def tagged(vendor: str, text: str) -> str:
    """``text`` under the fixed sender tag, on its own first line."""
    return f"{tag_line(vendor)}\n{text}"


class RateLimit:
    """A sliding one-minute count of write calls per vendor."""

    def __init__(self, limit: int = WRITES_PER_MINUTE, *, clock: Callable[[], float] = time.monotonic) -> None:
        self._limit = limit
        self._clock = clock
        self._lock = threading.Lock()
        self._seen: Dict[str, Deque[float]] = {}

    def take(self, vendor: str) -> bool:
        """Count one write; ``False`` (and nothing counted) when over the limit."""
        now = self._clock()
        with self._lock:
            seen = self._seen.setdefault(vendor, deque())
            while seen and now - seen[0] >= _RATE_WINDOW_S:
                seen.popleft()
            if len(seen) >= self._limit:
                return False
            seen.append(now)
            return True


@dataclass
class _Held:
    vendor: str
    tool: str
    arguments: Dict[str, Any]
    summary: str
    expires: float
    session: str = ""
    batchable: bool = False


@dataclass
class ReadBack:
    """Actions held for a second call. A ``confirm_id`` works once, for
    :data:`CONFIRM_TTL_S` seconds, for the vendor that asked."""

    clock: Callable[[], float] = time.monotonic
    _held: Dict[str, _Held] = field(default_factory=dict)
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def hold(self, vendor: str, tool: str, arguments: Dict[str, Any], summary: str, *, session: str = "",
             batchable: bool = False, label: str = "") -> Dict[str, Any]:
        """Hold one action. A batchable one also restarts the clock on the
        vendor's other batchable holds, so the first of several read back
        together does not run out while the rest are read. ``label`` names the
        action where it is listed later, when the summary holds private text."""
        now = self.clock()
        confirm_id = secrets.token_hex(4)
        expires = now + CONFIRM_TTL_S
        with self._lock:
            self._held = {k: v for k, v in self._held.items() if v.expires > now}
            if batchable:
                for other in self._held.values():
                    if other.vendor == vendor and other.batchable:
                        other.expires = expires
            self._held[confirm_id] = _Held(vendor, tool, dict(arguments), label or summary, expires, session, batchable)
        message = (f"{summary} Nothing has happened yet. Read this back to the owner, and only if they "
                   f"say yes, call confirm_action with confirm id {confirm_id} within a minute.")
        if batchable:
            message += (" Answers like this one may be confirmed together: when several are waiting, hold "
                        "each, read them back as one list, and when the owner says confirm, call confirm_all.")
        return {"confirm_id": confirm_id, "summary": summary, "message": message}

    def take(self, vendor: str, confirm_id: str) -> _Held:
        """The held action, removed so it cannot run twice; a spoken refusal
        for an unknown, used, expired or other vendor's id."""
        now = self.clock()
        key = str(confirm_id or "").strip().lower()
        with self._lock:
            held = self._held.get(key)
            if held is None:
                raise VoiceToolError("That confirmation is unknown or was already used. Nothing was done.")
            if held.vendor != vendor:
                raise VoiceToolError("That confirmation belongs to another assistant. Nothing was done.")
            del self._held[key]
        if held.expires <= now:
            raise VoiceToolError("That confirmation expired after a minute. Nothing was done; ask again.")
        return held

    def take_batch(self, vendor: str) -> List[Tuple[str, _Held]]:
        """Every batchable action ``vendor`` holds and that has not expired,
        oldest first, removed so none can run twice. The rest stay held."""
        now = self.clock()
        with self._lock:
            self._held = {k: v for k, v in self._held.items() if v.expires > now}
            taken = [(k, v) for k, v in self._held.items() if v.vendor == vendor and v.batchable]
            for key, _item in taken:
                del self._held[key]
        return taken

    def waiting(self, vendor: str) -> List[_Held]:
        """The actions ``vendor`` still holds that need their own confirm."""
        now = self.clock()
        with self._lock:
            return [v for v in self._held.values() if v.vendor == vendor and v.expires > now and not v.batchable]

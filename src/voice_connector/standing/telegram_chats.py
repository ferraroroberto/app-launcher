"""The Telegram chats a voice call may write to, and the one place that sends.

The chats are the alerts bot's (``telegram_bot_token``): **Coding alerts**
(``telegram_chat_id``) and **Coding log** (``telegram_chat_log``) from the
existing config, then the owner's own ``telegram_chats`` list, each entry a
``name``, a ``kind`` (``group``, ``direct`` or ``channel``) and a ``chat_id``.
The channel sessions' own bots (:mod:`src.launching.channel_profiles`) are
never read: their tokens stay theirs, so no send can land in a skill bot's chat.

The switches live in the ``voice_connector`` block under ``telegram``
(``enabled`` and ``chats``), off unless literally ``true``. They are kept out of
:class:`~src.voice_connector.standing.config.VoiceConnectorConfig` because the
tray restarts the connector when that changes; the webapp reads them on every
send instead. A chat is keyed by its name, so a renamed chat is off again.

Sending runs in the webapp, behind ``POST /api/voice-connector/telegram/send``: the
connector asks by chat name only. Nothing here logs or returns the token, a chat id or the text of a message.
"""

from __future__ import annotations

import logging
import re
import socket
import threading
import time
import urllib.error
from collections import deque
from dataclasses import dataclass
from typing import Any, Callable, Deque, Dict, List, Optional

from src.notify import NotifierError, TelegramNotifier
from src.webapp_config import WebappConfig

logger = logging.getLogger(__name__)

#: The key of the switches inside the ``voice_connector`` block.
BLOCK_KEY = "telegram"
KINDS = ("group", "direct", "channel")
_NAME_MAX = 60

#: Longer than this is not something read back and confirmed by ear.
MAX_CHARS = 1000
#: Messages one chat takes in :data:`RATE_WINDOW_S`.
MAX_PER_WINDOW = 5
RATE_WINDOW_S = 600.0
#: Leads every message, so the reader can tell it from an alert or typed text.
SIGNATURE = "🎙️ Sent by voice: "

#: ``send(token, chat_id, text)``; raises :class:`NotifierError`.
Transport = Callable[[str, str, str], None]


@dataclass(frozen=True)
class Chat:
    key: str
    name: str
    kind: str
    chat_id: str


class SendError(Exception):
    """A message that was not confirmed sent; ``status`` is its HTTP code,
    504 when Telegram may have taken it."""

    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status


def chat_key(name: Any) -> str:
    """The key a name is matched and switched by: ``Coding alerts`` -> ``coding-alerts``."""
    return re.sub(r"[\W_]+", "-", str(name or "").lower()).strip("-")


def chats(cfg: WebappConfig) -> List[Chat]:
    """Every configured chat; none without the bot's token. An entry that
    cannot be used is left out and logged by its position, never its content."""
    if not cfg.telegram_bot_token:
        return []
    rows: List[Dict[str, Any]] = [
        {"name": "Coding alerts", "kind": "group", "chat_id": cfg.telegram_chat_id},
        {"name": "Coding log", "kind": "group", "chat_id": cfg.telegram_chat_log},
    ]
    found: Dict[str, Chat] = {}
    for row in rows:
        if row["chat_id"]:
            key = chat_key(row["name"])
            found[key] = Chat(key, row["name"], row["kind"], str(row["chat_id"]))
    for number, row in enumerate(cfg.telegram_chats, start=1):
        name = " ".join(str(row.get("name") or "").split())
        kind, chat_id, key = row.get("kind"), str(row.get("chat_id") or "").strip(), chat_key(name)
        if not key or len(name) > _NAME_MAX or kind not in KINDS or not chat_id or key in found:
            logger.warning(f"⚠️ telegram_chats entry {number} left out: it needs its own name, a kind and a chat_id")
            continue
        found[key] = Chat(key, name, kind, chat_id)
    return list(found.values())


def _switches(cfg: WebappConfig) -> Dict[str, Any]:
    block = cfg.voice_connector if isinstance(cfg.voice_connector, dict) else {}
    held = block.get(BLOCK_KEY)
    return held if isinstance(held, dict) else {}


def _is_on(switches: Dict[str, Any], chat: Chat) -> bool:
    flags = switches.get("chats")
    return isinstance(flags, dict) and flags.get(chat.key) is True


def describe(cfg: WebappConfig) -> Dict[str, Any]:
    """The Settings group: the master switch and every chat with its own
    choice, which it keeps while the master is off."""
    switches = _switches(cfg)
    return {
        "enabled": switches.get("enabled") is True,
        "chats": [{"id": c.key, "name": c.name, "kind": c.kind, "on": _is_on(switches, c)} for c in chats(cfg)],
    }


def reachable(cfg: WebappConfig) -> List[Chat]:
    """The chats a send may go to now; none from a config that could not be read."""
    switches = _switches(cfg)
    if cfg.load_error or switches.get("enabled") is not True:
        return []
    return [c for c in chats(cfg) if _is_on(switches, c)]


def switched(block: Dict[str, Any], key: Optional[str], on: bool) -> Dict[str, Any]:
    """``block`` with the master (``key`` None) or one chat's switch moved."""
    held = block.get(BLOCK_KEY)
    held = dict(held) if isinstance(held, dict) else {}
    if key is None:
        held["enabled"] = on
    else:
        flags = held.get("chats")
        held["chats"] = {**(flags if isinstance(flags, dict) else {}), key: on}
    return {**block, BLOCK_KEY: held}


class ChatLimit:
    """A sliding count of the messages each chat was sent."""

    def __init__(self, *, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._lock = threading.Lock()
        self._seen: Dict[str, Deque[float]] = {}

    def take(self, key: str) -> bool:
        """Count one message; ``False`` (and nothing counted) over the limit."""
        now = self._clock()
        with self._lock:
            seen = self._seen.setdefault(key, deque())
            while seen and now - seen[0] >= RATE_WINDOW_S:
                seen.popleft()
            if len(seen) >= MAX_PER_WINDOW:
                return False
            seen.append(now)
            return True


_limit = ChatLimit()


def _telegram(token: str, chat_id: str, text: str) -> None:
    TelegramNotifier(token, chat_id).send_text(text)


_REFUSALS = {
    400: "Telegram refused it: the bot cannot find that chat. A person must press Start in the bot first",
    401: "Telegram refused the bot's token",
    403: "Telegram refused it: the bot is not in that chat, or was blocked there",
    429: "Telegram is limiting the bot; try again in a few minutes",
}


def _failure(exc: NotifierError) -> SendError:
    """What a failed send means. Only a refusal or a connection that never
    opened proves nothing was sent; anything else is not confirmed."""
    cause = exc.__cause__
    if isinstance(cause, urllib.error.HTTPError):
        if 400 <= cause.code < 500:
            return SendError(502, _REFUSALS.get(cause.code, f"Telegram refused it ({cause.code})"))
    elif isinstance(cause, urllib.error.URLError) and isinstance(
            cause.reason, (socket.gaierror, ConnectionRefusedError)):
        return SendError(502, "Telegram could not be reached, so nothing was sent")
    elif cause is None and "rejected the message" in str(exc):
        return SendError(502, "Telegram refused the message")
    return SendError(504, "Telegram did not confirm the message, so it may or may not have been sent")


def send(cfg: WebappConfig, chat: Any, text: Any, *, limit: Optional[ChatLimit] = None,
         transport: Optional[Transport] = None) -> Dict[str, Any]:
    """Send ``text`` to one switched-on chat, once and never again on its own.
    Everything is checked here as well as at the hold: a chat may have been
    switched off between the two."""
    key = chat_key(chat)
    target = next((c for c in reachable(cfg) if c.key == key), None)
    if target is None:
        raise SendError(404, "That Telegram chat is not switched on in Settings")
    body = text.strip() if isinstance(text, str) else ""
    if not body or len(body) > MAX_CHARS:
        raise SendError(422, f"A message must be 1 to {MAX_CHARS} characters")
    if not (limit or _limit).take(target.key):
        raise SendError(429, f"{target.name} already got {MAX_PER_WINDOW} messages in "
                             f"{int(RATE_WINDOW_S // 60)} minutes; try again later")
    try:
        (transport or _telegram)(cfg.telegram_bot_token, target.chat_id, SIGNATURE + body)
    except NotifierError as exc:
        failure = _failure(exc)
        logger.warning(f"⚠️ voice message to Telegram chat {target.name}: {failure}")
        raise failure from None
    logger.info(f"ℹ️ voice message sent to Telegram chat {target.name}: {len(body)} characters")
    return {"chat": target.name, "length": len(body)}

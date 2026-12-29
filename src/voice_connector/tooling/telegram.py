"""Writing to a switched-on Telegram chat by voice: the list, the hold and the
confirmed send. The launcher holds the bot and the chat ids
(:mod:`src.voice_connector.standing.telegram_chats`); this side knows names only.

A sent message cannot be unsent, so each is held for its own read-back, and
its text is kept out of the call log.
"""

from __future__ import annotations

from typing import Any, Dict, List

from src.voice_connector.answers import VoiceToolError, clip, read, write
from src.voice_connector.guard.guards import refusal
from src.voice_connector.launcher import Fetch, LauncherError, Post
from src.voice_connector.standing.telegram_chats import MAX_CHARS, chat_key

SEND = "telegram_send"
CHATS_ROUTE = "/api/voice-connector/telegram/chats"
SEND_ROUTE = "/api/voice-connector/telegram/send"

NONE_ON = ("No Telegram chat is switched on. The owner switches them on in the launcher's Settings, under "
           "Voice connector, Send to Telegram.")


def _reachable(fetch: Fetch) -> List[Dict[str, Any]]:
    rows = read(fetch, CHATS_ROUTE).get("chats")
    return [r for r in rows if isinstance(r, dict) and r.get("name")] if isinstance(rows, list) else []


def list_chats(fetch: Fetch) -> Dict[str, Any]:
    found = [{"name": r["name"], "kind": r.get("kind")} for r in _reachable(fetch)]
    return {"chats": found} if found else {"chats": [], "message": NONE_ON}


def hold(fetch: Fetch, chat: str, text: str) -> Dict[str, Any]:
    """The exact message to read back. A name is matched whole, never guessed."""
    rows = _reachable(fetch)
    if not rows:
        raise VoiceToolError(f"{NONE_ON} Nothing was sent.")
    key = chat_key(chat)
    found = next((r for r in rows if chat_key(r["name"]) == key), None)
    if found is None:
        names = ", ".join(str(r["name"]) for r in rows)
        raise VoiceToolError(f"That is not a switched-on Telegram chat. The chats are: {names}. Nothing was sent.")
    body = str(text or "").strip()
    if not body:
        raise VoiceToolError("Say what the message is. Nothing was sent.")
    if len(body) > MAX_CHARS:
        raise VoiceToolError(f"That message is {len(body)} characters and the most is {MAX_CHARS}. "
                             "Shorten it; nothing was sent.")
    refused = refusal(body, steer=False)
    if refused is not None:
        raise refused
    return {"arguments": {"chat": found["name"], "text": body},
            "summary": f"Send to {found['name']} on Telegram: \"{body}\"",
            "label": f"A Telegram message to {found['name']}, {len(body)} characters."}


def send_held(post: Post, arguments: Dict[str, Any]) -> Dict[str, Any]:
    """The confirmed send. An unconfirmed one is said as such, never repeated."""
    name, length = arguments["chat"], len(arguments["text"])
    try:
        write(post, SEND_ROUTE, arguments)
    except LauncherError as exc:
        detail = clip(exc.detail, 200).rstrip(".")
        if exc.status == 504:
            return {"chat": name, "verdict": "unconfirmed", "text_length": length,
                    "message": f"{detail}. Do not send it again before the owner has checked {name}."}
        raise VoiceToolError(f"Not sent to {name}: {detail}.") from exc
    return {"chat": name, "verdict": "sent", "text_length": length,
            "message": f"Sent to {name} on Telegram, {length} characters."}

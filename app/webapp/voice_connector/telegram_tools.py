"""``telegram_chats`` and ``telegram_send`` on one vendor's MCP server.

Both are always listed and read the owner's switches on every call, so a
switch in Settings applies at once without restarting the connector."""

from __future__ import annotations

from typing import Any, Awaitable, Callable, Dict

import anyio
from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations

from app.webapp.voice_connector.write_tools import WRITE, WriteContext, logged_write
from src.voice_connector.answers import clip
from src.voice_connector.tooling import telegram

_READ = ToolAnnotations(read_only_hint=True, open_world_hint=False)


def register_telegram(server: MCPServer, ctx: WriteContext,
                      logged_read: Callable[..., Awaitable[Dict[str, Any]]]) -> None:
    @server.tool(description="The Telegram chats the owner switched on: the only ones telegram_send can reach.",
                 annotations=_READ)
    async def telegram_chats() -> Dict[str, Any]:
        return await logged_read(ctx.call_log, ctx.vendor, "telegram_chats",
                                 lambda: anyio.to_thread.run_sync(telegram.list_chats, ctx.fetch))

    @server.tool(description=("Send a text message to one Telegram chat, named as telegram_chats lists it. For a "
                              "message meant for several people, call this once per person with that person's own "
                              "chat; never use a shared chat in its place. Nothing is sent yet: read the summary "
                              "back to the owner and call confirm_action only if they say yes, once per message."),
                 annotations=WRITE)
    async def telegram_send(chat: str, text: str) -> Dict[str, Any]:
        def body() -> Dict[str, Any]:
            plan = telegram.hold(ctx.fetch, chat, text)
            held = ctx.readback.hold(ctx.vendor, telegram.SEND, plan["arguments"], plan["summary"],
                                     label=plan["label"])
            # The log keeps the chat and the length, never the words.
            return {**held, "verdict": "held",
                    "logged": {"confirm_id": held["confirm_id"], "summary": plan["label"]}}
        return await logged_write(ctx, telegram.SEND, body, text_length=len(text or ""),
                                  request={"chat": clip(chat, 60)})

"""The machine tools on one vendor's MCP server: three reads of the hub and
one guarded action, held for read-back like a stop."""

from __future__ import annotations

from typing import Any, Awaitable, Callable, Dict, Optional

import anyio
from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations

from app.webapp.voice_connector.write_tools import (
    WRITE,
    WriteContext,
    hold_action,
    logged_write,
)
from src.voice_connector.tooling import machine

_READ = ToolAnnotations(read_only_hint=True, open_world_hint=False)


def register_machine(server: MCPServer, ctx: WriteContext,
                     logged_read: Callable[..., Awaitable[Dict[str, Any]]]) -> None:
    async def read(tool: str, body: Callable[[], Dict[str, Any]], request: Dict[str, Any]) -> Dict[str, Any]:
        return await logged_read(ctx.call_log, ctx.vendor, tool,
                                 lambda: anyio.to_thread.run_sync(body), request=request)

    @server.tool(description=("The processes running on this PC, biggest first: sort is memory (default) or cpu, "
                              "query keeps those whose name holds those words, page reads on."),
                 annotations=_READ)
    async def machine_processes(query: Optional[str] = None, sort: str = "memory", page: int = 1) -> Dict[str, Any]:
        return await read("machine_processes", lambda: machine.processes(ctx.machine, query, sort, page),
                          {"query": query, "sort": sort, "page": page})

    @server.tool(description="This PC's resources: RAM, CPU, commit, drive space, the top processes and the verdict.",
                 annotations=_READ)
    async def machine_report() -> Dict[str, Any]:
        return await read("machine_report", lambda: machine.report(ctx.machine), {})

    @server.tool(description=("The processes on this PC that look stuck, runaway or orphaned, each with why; "
                              "page reads on."),
                 annotations=_READ)
    async def machine_flags(page: int = 1) -> Dict[str, Any]:
        return await read("machine_flags", lambda: machine.flags(ctx.machine, page), {"page": page})

    @server.tool(description=("Recover this PC. action is stop-process (give pid from machine_flags), wsl-terminate "
                              "(give distro), wsl-shutdown, docker-restart, container-restart (give container) or "
                              "docker-prune. Nothing happens yet: read the whole summary back, every item it takes "
                              "down, and call confirm_action only if the owner says yes."),
                 annotations=WRITE)
    async def machine_action(action: str, pid: Optional[int] = None, distro: Optional[str] = None,
                             container: Optional[str] = None) -> Dict[str, Any]:
        def body() -> Dict[str, Any]:
            plan = machine.hold(ctx.machine, action, pid=pid, distro=distro, container=container)
            return hold_action(ctx, machine.TOOL, plan["arguments"], plan["summary"])
        return await logged_write(ctx, machine.TOOL, body,
                                  request={"action": action, "pid": pid, "distro": distro, "container": container})

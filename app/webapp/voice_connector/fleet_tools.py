"""Registers the read tools of :mod:`src.voice_connector.tooling.fleet_reads`
on a vendor's server."""

from __future__ import annotations

import json
from typing import Any, Awaitable, Callable, Dict, List, Optional

import anyio
from mcp.server.mcpserver import MCPServer
from mcp.types import CallToolResult, ImageContent, TextContent, ToolAnnotations

from src.voice_connector.guard.call_log import CallLog
from src.voice_connector.launcher import Fetch
from src.voice_connector.tooling import fleet_reads

_READ = ToolAnnotations(read_only_hint=True, open_world_hint=False)


def register_fleet_reads(server: MCPServer, call_log: CallLog, vendor: str, fetch: Fetch,
                         logged_read: Callable[..., Awaitable[Dict[str, Any]]]) -> None:
    def run(tool: str, fn: Callable[..., Dict[str, Any]], request: Dict[str, Any]) -> Awaitable[Dict[str, Any]]:
        return logged_read(call_log, vendor, tool,
                           lambda: anyio.to_thread.run_sync(fn, fetch, *request.values()), request=request)

    @server.tool(description=("One GitHub issue by repo and number: title, body, labels, newest comments and its "
                              "parent and stage issues with their state."), annotations=_READ)
    async def read_issue(repo: str, number: int) -> Dict[str, Any]:
        return await run("read_issue", fleet_reads.read_issue, {"repo": repo, "number": number})

    @server.tool(description=("Every open owner check, set-aside ones too, with what each asks the owner to "
                              "validate; repo keeps those that touch that repo."), annotations=_READ)
    async def list_owner_checks(repo: Optional[str] = None) -> Dict[str, Any]:
        return await run("list_owner_checks", fleet_reads.list_owner_checks, {"repo": repo})

    @server.tool(description=("A PR's or issue's proof: the judge's verdict, doubts and per-criterion results, the "
                              "owner's notes, and the proof report's text and screenshots as images."),
                 annotations=_READ)
    async def read_proof(repo: str, number: int) -> CallToolResult:
        shots: List[Dict[str, str]] = []

        async def body() -> Dict[str, Any]:
            answer, found = await anyio.to_thread.run_sync(fleet_reads.read_proof, fetch, repo, number)
            shots.extend(found)
            return answer

        # The images stay out of the call log, which keeps every answer.
        answer = await logged_read(call_log, vendor, "read_proof", body, request={"repo": repo, "number": number})
        content: List[Any] = [TextContent(type="text", text=json.dumps(answer, ensure_ascii=False))]
        for shot in shots:
            content.append(TextContent(type="text", text=f"Screenshot: {shot['label']}"))
            content.append(ImageContent(type="image", data=shot["png_base64"], mime_type="image/png"))
        return CallToolResult(content=content, structured_content=answer)

    @server.tool(description=("The chief's plan grouped as the Board's plan card: queued, in progress, waiting on "
                              "you, blocked, umbrellas, not loaded and closed, with why a row is held and what "
                              "clears it; repo narrows it."), annotations=_READ)
    async def read_plan_groups(repo: Optional[str] = None) -> Dict[str, Any]:
        return await run("read_plan_groups", fleet_reads.read_plan_groups, {"repo": repo})

    @server.tool(description=("The open design-review findings per repo (rule, severity, summary, screens, worst "
                              "screen) with the latest note; repo narrows it."), annotations=_READ)
    async def list_design_findings(repo: Optional[str] = None) -> Dict[str, Any]:
        return await run("list_design_findings", fleet_reads.list_design_findings, {"repo": repo})

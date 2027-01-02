"""The voice connector's write tools on one vendor's MCP server.

Every write passes the same gate, in this order, before its body runs:

1. the armed window (:mod:`src.voice_connector.guard.armed`): outside it the tool
   answers "not armed" and calls no launcher route;
2. the rate limit (:class:`src.voice_connector.guard.guards.RateLimit`);
3. the tool's own refusals (secret or destructive text), then its one launcher
   write. ``stop_session``, ``compact_and_quit``, a ``yolo`` dispatch and the
   answer tools only hold the action; a second call, ``confirm_action``, carries it out.
   An app domain's write (:mod:`.domain_tools`) is held the same way, and
   so are ``remember`` and ``forget`` (:mod:`src.voice_connector.standing.memory`),
   a machine action (:mod:`.machine_tools`, after the hub's own dry run) and every Telegram message (:mod:`.telegram_tools`), whose text is not logged.
   ``confirm_all`` carries out every held routine owner-check answer at
   once while batching is on (:mod:`src.voice_connector.guard.batching`).

``turn_off_batching`` is the one write outside the gate: it only takes power
away, so the owner can always reach it, armed or not.

Each call is one line in the call log with its action, verdict, arguments and
answer. A ``send_message`` (or ``message_chief``, the same send) answers as soon as its delivery is known and never
waits for the session's reply: ``wait_for_reply`` brings it. The whole call,
the launcher's wait for a booting session included, stays inside
:data:`~src.voice_connector.standing.config.CALL_BUDGET_S`.
"""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Awaitable, Callable, Dict, List, Mapping, Optional

import anyio
from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations

from src.clients.hub_machine import HubMachine
from src.voice_connector.answers import VoiceToolError
from src.voice_connector.guard import armed, batching
from src.voice_connector.guard.call_log import CallLog
from src.voice_connector.guard.guards import SLOW_DOWN, RateLimit, ReadBack, Refused
from src.voice_connector.launcher import Fetch, Post
from src.voice_connector.standing import memory
from src.voice_connector.standing.config import CALL_BUDGET_S
from src.voice_connector.tooling import (
    board_writes,
    chief_answers,
    domains,
    machine,
    prompt_answers,
    reading,
    sessions,
    starting,
    steering,
    telegram,
)
from src.voice_connector.tooling.app_capabilities import DomainSource

logger = logging.getLogger(__name__)

# No write is marked destructive, the held ones included: a vendor app asks
# again on every call of a tool so marked, whatever the owner saved, which
# breaks hands-free use. The safety is the server's: the armed window, the rate
# limit, the text refusals and the read-back.
WRITE = ToolAnnotations(read_only_hint=False, destructive_hint=False, idempotent_hint=False, open_world_hint=False)


class _Blocked(VoiceToolError):
    """A write the gate stopped before its body ran; ``verdict`` names why."""

    def __init__(self, verdict: str, message: str) -> None:
        super().__init__(message)
        self.verdict = verdict


@dataclass
class WriteContext:
    """What every write tool of one vendor shares."""

    vendor: str
    call_log: CallLog
    fetch: Fetch
    post: Post
    rate: RateLimit
    readback: ReadBack = field(default_factory=ReadBack)
    armed_path: Optional[Path] = None
    # The app domains switched on, by name: their tools and their held writes.
    domains: Mapping[str, DomainSource] = field(default_factory=dict)
    # Settings > Chief > Batch confirm by voice, read live on every call.
    batching_on: Callable[[], bool] = batching.enabled
    # The owner's standing notes file; ``None`` is the live one.
    memory_path: Optional[Path] = None
    # Where the next wait on a session picks up; shared with wait_for_reply.
    resume: reading.ResumePoints = field(default_factory=reading.ResumePoints)
    # The hub's machine routes: its reads, dry runs and confirmed actions.
    machine: HubMachine = field(default_factory=HubMachine)
    # The clock a send's timing and resume points run on (tests pass a fake).
    clock: Callable[[], float] = time.monotonic

    def gate(self) -> None:
        if armed.seconds_left(self.armed_path) <= 0:
            raise _Blocked("not-armed", armed.NOT_ARMED)
        if not self.rate.take(self.vendor):
            raise _Blocked("rate-limited", SLOW_DOWN)


def caller_gone(mcp_ctx: Context) -> Callable[[], Awaitable[bool]]:
    """Whether the HTTP request behind this tool call has closed, so an
    abandoned voice chat leaves no wait for a reply running. Unknown reads as
    still there: the wait then ends at its own timeout."""

    async def gone() -> bool:
        try:
            request = mcp_ctx.request_context.request
            is_disconnected = getattr(request, "is_disconnected", None)
            return bool(is_disconnected and await is_disconnected())
        except Exception:  # noqa: BLE001 - any failure here means "cannot tell"
            return False

    return gone


def step_reporter(mcp_ctx: Context, vendor: str, tool: str) -> Optional[reading.StepSink]:
    """Push each new step of a wait as an MCP ``notifications/progress``, when
    the caller asked for progress on this call; ``None`` when it did not.

    The one signal a vendor's voice app gives that it can show progress is a
    progress token on the call, so each call logs whether it carried one: that
    is the probe (docs/interaction/voice-connector.md, "Intermediate steps"). The steps
    stay in the answer either way, so a caller that ignores the pushes loses
    nothing."""
    try:
        meta = mcp_ctx.request_context.meta
        token = (meta.get("progress_token", meta.get("progressToken")) if isinstance(meta, dict)
                 else getattr(meta, "progress_token", None))
    except Exception:  # noqa: BLE001 - "cannot tell" reads as no token
        token = None
    logger.info(f"ℹ️ voice connector {vendor} {tool}: progress token {'sent' if token is not None else 'not sent'}")
    if token is None:
        return None

    async def push(step: str, number: int) -> None:
        await mcp_ctx.report_progress(number, message=step)

    return push


async def _run_body(run: Callable[[], Dict[str, Any]], answer_by: Optional[float],
                    overdue: Optional[Callable[[], Dict[str, Any]]]) -> Dict[str, Any]:
    """``run`` off the event loop; past ``answer_by`` seconds the call answers
    ``overdue()`` and the thread is left to finish on its own."""
    if answer_by is None or overdue is None:
        return await anyio.to_thread.run_sync(run)
    with anyio.move_on_after(answer_by):
        return await anyio.to_thread.run_sync(run, abandon_on_cancel=True)
    return overdue()


async def logged_write(
    ctx: WriteContext, tool: str, body: Callable[[], Dict[str, Any]], *, text_length: int = 0,
    request: Optional[Dict[str, Any]] = None,
    then: Optional[Callable[[Dict[str, Any]], Dict[str, Any]]] = None,
    gated: bool = True,
    answer_by: Optional[float] = None,
    overdue: Optional[Callable[[], Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """Gate one write, run it off the event loop, and log it with its
    arguments (``request``) and its answer. A body's answer may carry
    ``verdict``, ``action``, ``text_length`` and ``logged`` (what the log keeps
    in place of the answer) for the log; all are taken out of what the voice
    model hears. ``then`` finishes a successful answer before it is
    logged, as a send's hand-over to ``wait_for_reply`` does. ``gated=False`` skips the
    armed window and the rate limit, for a write that only takes power away.
    A body still running after ``answer_by`` seconds is answered by
    ``overdue()`` instead, and carries on in its thread."""
    started = time.perf_counter()
    verdict, session, action = "error", "", tool
    response: Any = None

    def run() -> Dict[str, Any]:
        if gated:
            ctx.gate()
        return body()

    try:
        result = dict(await _run_body(run, answer_by, overdue))
        verdict = str(result.pop("verdict", "") or "ok")
        action = str(result.pop("action", "") or tool)
        session = str(result.get("session") or "")
        text_length = int(result.pop("text_length", text_length))
        logged = result.pop("logged", None)
        if then is not None:
            result = then(result)
        response = logged or result
        return result
    except _Blocked as exc:
        verdict = exc.verdict
        response = str(exc)
        raise ToolError(str(exc)) from exc
    except Refused as exc:
        verdict = f"refused:{exc.kind}"
        response = str(exc)
        logger.info(f"ℹ️ voice connector {ctx.vendor} {tool}: refused as {exc.kind}")
        raise ToolError(str(exc)) from exc
    except VoiceToolError as exc:
        verdict = "refused"
        response = str(exc)
        logger.info(f"ℹ️ voice connector {ctx.vendor} {tool}: {exc}")
        raise ToolError(str(exc)) from exc
    except Exception as exc:
        response = f"error: {exc}"
        raise
    finally:
        ctx.call_log.record(
            vendor=ctx.vendor, tool=tool, verdict=verdict,
            duration_ms=(time.perf_counter() - started) * 1000,
            text_length=text_length, session=session, action=action,
            request=request, response=response,
        )


def _held(ctx: WriteContext, tool: str, arguments: Dict[str, Any], summary: str, session: str = "") -> Dict[str, Any]:
    together = batching.batchable(tool, arguments) and ctx.batching_on()
    return {**ctx.readback.hold(ctx.vendor, tool, arguments, summary, session=session, batchable=together),
            "session": session, "verdict": "held"}


# A machine action is held the same way, from its own module.
hold_action = _held


def _log_late_action(ctx: WriteContext, result: Dict[str, Any]) -> None:
    """The end of a machine action whose confirm answered while it still ran."""
    verdict, action = str(result.pop("verdict", "")), str(result.pop("action", ""))
    logger.info(f"ℹ️ voice connector {ctx.vendor} {action}: finished after its call answered: {verdict}")
    ctx.call_log.record(vendor=ctx.vendor, tool="confirm_action", verdict=f"late:{verdict}", duration_ms=0,
                        action=action, response=result)


def _confirmed(ctx: WriteContext, confirm_id: str) -> Dict[str, Any]:
    """Carry out one held action, once."""
    return _carry_out(ctx, ctx.readback.take(ctx.vendor, confirm_id))


def _carry_out(ctx: WriteContext, held: Any) -> Dict[str, Any]:
    args = held.arguments
    if held.tool == "stop_session":
        result = steering.stop_session(ctx.post, args["session_id"], args["short"], args["name"])
    elif held.tool == "compact_and_quit":
        result = steering.compact_and_quit(ctx.post, args["session_id"], args["short"], args["name"])
    elif held.tool == "dispatch_issue":
        result = board_writes.dispatch_issue(ctx.post, args["repo"], args["number"], args["mode"])
    elif held.tool in _ANSWER_SENDS:
        result = _ANSWER_SENDS[held.tool](ctx.fetch, ctx.post, args)
    elif held.tool in (memory.REMEMBER, memory.FORGET):
        result = memory.carry_out(held.tool, args, ctx.memory_path)
    elif held.tool == machine.TOOL:
        # The result names its own action ("machine:docker-restart") for the log.
        return machine.send_held(ctx.machine, args, lambda result: _log_late_action(ctx, result))
    elif held.tool == telegram.SEND:
        result = telegram.send_held(ctx.post, args)
    elif held.tool.endswith(domains.RUN_SUFFIX):
        # The domain's result names its own action ("home:ac_off") for the log.
        return domains.send_held(ctx.domains, args)
    else:  # pragma: no cover - hold() is only ever called with the tools above
        raise VoiceToolError("That confirmation cannot be carried out.")
    return {**result, "action": held.tool}


def _confirm_batch(ctx: WriteContext) -> Dict[str, Any]:
    """Carry out every routine answer this vendor holds, each once, each read
    again before it is sent; one that fails does not stop the rest. Each is
    its own call-log line, with the answer tool as its action."""
    if not ctx.batching_on():
        raise VoiceToolError(batching.IS_OFF)
    taken = ctx.readback.take_batch(ctx.vendor)
    if not taken:
        raise VoiceToolError("No answer is waiting to be confirmed together, so nothing was done.")
    items: List[Dict[str, Any]] = []
    for confirm_id, held in taken:
        started = time.perf_counter()
        try:
            result = _carry_out(ctx, held)
            verdict, message = str(result.get("verdict") or "ok"), str(result.get("message") or "")
        except VoiceToolError as exc:
            verdict, message = "refused", str(exc)
        except Exception as exc:  # noqa: BLE001 - one failed answer must not stop the batch
            logger.warning(f"⚠️ voice connector {ctx.vendor} confirm_all: {held.tool} failed: {exc}")
            verdict, message = "error", "That one failed, so it was not sent."
        ctx.call_log.record(vendor=ctx.vendor, tool="confirm_all", verdict=verdict,
                            duration_ms=(time.perf_counter() - started) * 1000, session=held.session,
                            action=held.tool, request={"confirm_id": confirm_id}, response=message)
        items.append({"summary": held.summary, "done": verdict not in ("refused", "error"), "message": message})
    done = sum(1 for item in items if item["done"])
    parts = [f"Carried out {done} of {len(items)} answers together."]
    parts += [f"Not sent: {item['summary']} {item['message']}" for item in items if not item["done"]]
    still = [h.summary for h in ctx.readback.waiting(ctx.vendor)]
    if still:
        parts.append(f"Still waiting for their own confirm: {' '.join(still)}")
    logger.info(f"ℹ️ voice connector {ctx.vendor} confirm_all: {done} of {len(items)} carried out")
    return {"items": items, "still_waiting": still, "message": " ".join(parts),
            "verdict": "ok" if done == len(items) else "partial", "action": f"confirm_all:{len(items)}"}


# What confirm_action runs for each answer tool's held answer.
_ANSWER_SENDS = {
    "answer_question": prompt_answers.question_send,
    "answer_questions": prompt_answers.questions_send,
    "answer_plan": prompt_answers.plan_send,
    "answer_permission": prompt_answers.permission_send,
    "answer_chief": chief_answers.chief_send,
}


def _hold_answer(ctx: WriteContext, tool: str, plan: Dict[str, Any]) -> Dict[str, Any]:
    return _held(ctx, tool, plan["arguments"], plan["summary"], plan["session"])


class _LateSend:
    """Who answers a send that outlived its call: the send's own result when
    it came in time, else the "still getting ready" answer, decided once."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._result: Optional[Dict[str, Any]] = None
        self._answered = False

    def finished(self, result: Dict[str, Any]) -> bool:
        """Record the send's result; whether the call had already answered without it."""
        with self._lock:
            self._result = result
            return self._answered

    def give_up(self) -> Optional[Dict[str, Any]]:
        """The send's result if it just came in; otherwise ``None``, and it is late from now."""
        with self._lock:
            if self._result is None:
                self._answered = True
            return self._result


def _log_late_send(ctx: WriteContext, tool: str, began: float, request: Dict[str, Any],
                   result: Dict[str, Any]) -> None:
    """The outcome of a send the call answered before it finished: its own
    call-log line, and where the next wait_for_reply on it starts reading."""
    target = result.pop(steering.TARGET, None)
    start = result.pop(steering.WAIT_FROM, None)
    verdict = str(result.pop("verdict", "") or "ok")
    if target is not None and result.get("delivery") == steering.DELIVERED:
        ctx.resume.keep(target.session_id, start, ctx.clock(), if_none=True)
    logger.info(f"ℹ️ voice connector {ctx.vendor} {tool}: finished after its call answered: {verdict}")
    ctx.call_log.record(vendor=ctx.vendor, tool=tool, verdict=f"late:{verdict}",
                        duration_ms=(ctx.clock() - began) * 1000, session=str(result.get("session") or ""),
                        action=tool, request=request, response=result)


def _reply_comes_next(ctx: WriteContext, result: Dict[str, Any]) -> Dict[str, Any]:
    """A send's answer, with a delivered one's reply left to the next
    ``wait_for_reply``: that wait starts reading where the session stood
    before the send, so a reply written between the two calls is heard."""
    target = result.pop(steering.TARGET, None)
    start = result.pop(steering.WAIT_FROM, None)
    if target is not None and result.get("delivery") == steering.DELIVERED:
        ctx.resume.keep(target.session_id, start, ctx.clock())
        # "Sent" is what the owner hears next: the update gap counts from it.
        ctx.resume.heard(target.session_id, ctx.clock())
    return result


async def send_and_answer(ctx: WriteContext, session: str, text: str,
                          tool: str = "send_message") -> Dict[str, Any]:
    """``send_message``'s body, logged as ``tool``: the send, answered as soon as its delivery is
    known, inside :data:`CALL_BUDGET_S`. A send still in the launcher's wait
    for a booting session at the budget's end is answered as still getting
    ready; it goes in once when the session is, and its own outcome is logged
    then."""
    began = ctx.clock()
    request = {"session": session, "text": text}
    late = _LateSend()

    def body() -> Dict[str, Any]:
        result = steering.send_message(ctx.fetch, ctx.post, ctx.vendor, session, text)
        if late.finished(result):
            _log_late_send(ctx, tool, began, request, dict(result))
        return result

    def overdue() -> Dict[str, Any]:
        return late.give_up() or steering.still_getting_ready(session)

    return await logged_write(ctx, tool, body, text_length=len(text or ""), request=request,
                              then=lambda result: _reply_comes_next(ctx, result),
                              answer_by=CALL_BUDGET_S, overdue=overdue)


def register_session_writes(server: MCPServer, ctx: WriteContext) -> None:
    """``send_message``, ``message_chief`` and the tools that open sessions."""

    @server.tool(description=("Send a message to a session, or to chief, under a tag saying it was spoken by "
                              "voice. Answers delivered, queued, unconfirmed or failed; never resend on your own. "
                              "It never carries the session's reply: when delivered, tell the owner it was sent and "
                              "call wait_for_reply for that session next, again and again until it finishes."),
                 annotations=WRITE)
    async def send_message(session: str, text: str) -> Dict[str, Any]:
        return await send_and_answer(ctx, session, text)

    @server.tool(description=("Send a message to the chief, under a tag saying it was spoken by voice; use it "
                              "when the owner asks or tells the chief something. It answers as send_message does: "
                              "never resend, and when delivered call wait_for_reply for chief."),
                 annotations=WRITE)
    async def message_chief(text: str) -> Dict[str, Any]:
        return await send_and_answer(ctx, sessions.CHIEF, text, tool="message_chief")

    @server.tool(description=("Start a coding session in a project. agent is claude (default), codex, "
                              "antigravity, copilot, pi or grok; model and effort are optional."),
                 annotations=WRITE)
    async def start_session(project: str, agent: Optional[str] = None, model: Optional[str] = None,
                            effort: Optional[str] = None) -> Dict[str, Any]:
        return await logged_write(ctx, "start_session", lambda: starting.start_session(
            ctx.fetch, ctx.post, project, agent, model, effort),
            request={"project": project, "agent": agent, "model": model, "effort": effort})

    @server.tool(description=("Start a Claude session resumed on one of a project's past conversations; name "
                              "it by its number from list_past_conversations or by its title."),
                 annotations=WRITE)
    async def resume_session(project: str, conversation: str) -> Dict[str, Any]:
        return await logged_write(ctx, "resume_session", lambda: starting.resume_session(
            ctx.fetch, ctx.post, project, conversation),
            request={"project": project, "conversation": conversation})

    @server.tool(description="Make sure the chief is running; a running chief is kept as it is.",
                 annotations=WRITE)
    async def start_chief() -> Dict[str, Any]:
        return await logged_write(ctx, "start_chief", lambda: starting.start_chief(ctx.post), request={})

    @server.tool(description="Start a new Life OS conversation in a skill, optionally on a chosen model.",
                 annotations=WRITE)
    async def new_conversation(skill: str, model: Optional[str] = None) -> Dict[str, Any]:
        return await logged_write(ctx, "new_conversation", lambda: starting.new_conversation(
            ctx.fetch, ctx.post, skill, model), request={"skill": skill, "model": model})

    @server.tool(description=("Resume a Life OS conversation by its number or title from list_conversations, "
                              "or the newest one when none is named. One already open answers with its session."),
                 annotations=WRITE)
    async def resume_conversation(skill: str, conversation: Optional[str] = None) -> Dict[str, Any]:
        return await logged_write(ctx, "resume_conversation", lambda: starting.resume_conversation(
            ctx.fetch, ctx.post, skill, conversation),
            request={"skill": skill, "conversation": conversation})


def register_steer_writes(server: MCPServer, ctx: WriteContext) -> None:
    """Rename, model, compact, stop, compact and quit, the Board's issue tools and ``confirm_action``."""

    @server.tool(description="Rename a session, as its menu does.", annotations=WRITE)
    async def rename_session(session: str, title: str) -> Dict[str, Any]:
        return await logged_write(ctx, "rename_session", lambda: steering.rename_session(
            ctx.fetch, ctx.post, session, title), text_length=len(title or ""),
            request={"session": session, "title": title})

    @server.tool(description="Switch a session's model, for example opus or sonnet, as its model chip does.",
                 annotations=WRITE)
    async def switch_model(session: str, model: str) -> Dict[str, Any]:
        return await logged_write(ctx, "switch_model", lambda: steering.switch_model(
            ctx.fetch, ctx.post, session, model), request={"session": session, "model": model})

    @server.tool(description=("Compact a Claude session, as its menu does; the session carries on. Answers "
                              "delivered, queued, unconfirmed or failed; never ask again on your own."),
                 annotations=WRITE)
    async def compact_session(session: str) -> Dict[str, Any]:
        return await logged_write(ctx, "compact_session", lambda: steering.compact_session(
            ctx.fetch, ctx.post, session), request={"session": session})

    @server.tool(description=("Stop a session cleanly (it can be resumed). Nothing happens yet: read the summary "
                              "back to the owner and call confirm_action only if they say yes."),
                 annotations=WRITE)
    async def stop_session(session: str) -> Dict[str, Any]:
        def body() -> Dict[str, Any]:
            plan = steering.stop_summary(ctx.fetch, session)
            return _held(ctx, "stop_session", plan["arguments"], plan["summary"], plan["session"])
        return await logged_write(ctx, "stop_session", body, request={"session": session})

    @server.tool(description=("Compact a Claude session and then quit it (it can be resumed), as its menu's "
                              "Compact and quit does; use this, not compact_session then stop_session. Nothing "
                              "happens yet: read the summary back to the owner and call confirm_action only if "
                              "they say yes."),
                 annotations=WRITE)
    async def compact_and_quit(session: str) -> Dict[str, Any]:
        def body() -> Dict[str, Any]:
            plan = steering.compact_and_quit_summary(ctx.fetch, session)
            return _held(ctx, "compact_and_quit", plan["arguments"], plan["summary"], plan["session"])
        return await logged_write(ctx, "compact_and_quit", body, request={"session": session})

    @server.tool(description=("Start work on a GitHub issue as the Board's dispatch bar does; mode is start or "
                              "yolo. A yolo dispatch waits for confirm_action after the owner hears it read back."),
                 annotations=WRITE)
    async def dispatch_issue(repo: str, number: int, mode: str = "start") -> Dict[str, Any]:
        def body() -> Dict[str, Any]:
            args = board_writes.dispatch_args(repo, number, mode)
            if args["mode"] == "yolo":
                return _held(ctx, "dispatch_issue", args, board_writes.dispatch_summary(args))
            return board_writes.dispatch_issue(ctx.post, args["repo"], args["number"], args["mode"])
        return await logged_write(ctx, "dispatch_issue", body,
                                  request={"repo": repo, "number": number, "mode": mode})

    @server.tool(description="File a GitHub issue in a repository; it starts nothing.", annotations=WRITE)
    async def file_issue(repo: str, title: str, body: str = "") -> Dict[str, Any]:
        return await logged_write(ctx, "file_issue", lambda: board_writes.file_issue(
            ctx.post, repo, title, body), text_length=len(title or "") + len(body or ""),
            request={"repo": repo, "title": title, "body": body})

    @server.tool(description=("Carry out an action held for read-back (a stop, a compact and quit, a yolo dispatch, an answer, a note, a machine action or a "
                              "Telegram message), "
                              "after the owner said yes. Each confirm id works once, within a minute."),
                 annotations=WRITE)
    async def confirm_action(confirm_id: str) -> Dict[str, Any]:
        return await logged_write(ctx, "confirm_action", lambda: _confirmed(ctx, confirm_id),
                                  request={"confirm_id": confirm_id})


def register_batch_writes(server: MCPServer, ctx: WriteContext) -> None:
    """``confirm_all`` and ``turn_off_batching``, the same on every vendor path."""

    @server.tool(description=("Carry out, together, every routine owner-check answer (Validated, Done or "
                              "Pending) held for read-back, after the owner heard them read back as one list "
                              "and said confirm. Anything else still needs confirm_action with its own id."),
                 annotations=WRITE)
    async def confirm_all() -> Dict[str, Any]:
        return await logged_write(ctx, "confirm_all", lambda: _confirm_batch(ctx), request={})

    @server.tool(description=("Turn batch confirm off at once, when the owner asks to stop confirming answers "
                              "together. It cannot turn batching on; the owner does that in Settings."),
                 annotations=WRITE)
    async def turn_off_batching() -> Dict[str, Any]:
        return await logged_write(ctx, "turn_off_batching", lambda: batching.turn_off(ctx.post),
                                  request={}, gated=False)


def register_answer_writes(server: MCPServer, ctx: WriteContext) -> None:
    """The five answer tools. Each reads the prompt and holds the exact
    answer for read-back; ``confirm_action`` sends it."""
    readback = ("Nothing is sent yet: read the summary back to the owner and call confirm_action only if "
                "they say yes.")

    @server.tool(description=("Answer the question a session waits on: choice is an option's number or "
                              "label, text the answer in the owner's own words. " + readback),
                 annotations=WRITE)
    async def answer_question(session: str, choice: Optional[str] = None,
                              text: Optional[str] = None) -> Dict[str, Any]:
        return await logged_write(ctx, "answer_question", lambda: _hold_answer(
            ctx, "answer_question", prompt_answers.question_hold(ctx.fetch, session, choice, text)),
            text_length=len(text or ""), request={"session": session, "choice": choice, "text": text})

    @server.tool(description=("Answer a round of several questions a session waits on (list_pending_prompts counts "
                              "them across its groups). answers is a list of {question: the number, choice: an "
                              "option's number or label, or 'recommended', text: the owner's words}; "
                              "rest_recommended true takes each question not listed at its recommended option. "
                              "The groups are sent in order. " + readback),
                 annotations=WRITE)
    async def answer_questions(session: str, answers: Optional[List[Dict[str, Any]]] = None,
                               rest_recommended: bool = False) -> Dict[str, Any]:
        return await logged_write(ctx, "answer_questions", lambda: _hold_answer(
            ctx, "answer_questions", prompt_answers.questions_hold(ctx.fetch, session, answers, rest_recommended)),
            text_length=sum(len(str(a.get("text") or "")) for a in answers or [] if isinstance(a, dict)),
            request={"session": session, "answers": answers, "rest_recommended": rest_recommended})

    @server.tool(description=("Answer a session's plan prompt: option is the option's number or label; "
                              "feedback sends the plan back with what to change. " + readback),
                 annotations=WRITE)
    async def answer_plan(session: str, option: Optional[str] = None,
                          feedback: Optional[str] = None) -> Dict[str, Any]:
        return await logged_write(ctx, "answer_plan", lambda: _hold_answer(
            ctx, "answer_plan", prompt_answers.plan_hold(ctx.fetch, session, option, feedback)),
            text_length=len(feedback or ""), request={"session": session, "option": option, "feedback": feedback})

    @server.tool(description=("Answer a permission prompt on one of the owner's own sessions or a Telegram channel session: answer is "
                              "allow (once) or deny. " + readback),
                 annotations=WRITE)
    async def answer_permission(session: str, answer: str) -> Dict[str, Any]:
        return await logged_write(ctx, "answer_permission", lambda: _hold_answer(
            ctx, "answer_permission", prompt_answers.permission_hold(ctx.fetch, session, answer)),
            request={"session": session, "answer": answer})

    @server.tool(description=("Answer one of the chief's questions (item is its number in "
                              "list_pending_prompts' chief questions) or an owner check (item is its repo#number), "
                              "as the Board's answer sheet does. choice is an option, text the owner's words. "
                              + readback),
                 annotations=WRITE)
    async def answer_chief(item: str, choice: Optional[str] = None,
                           text: Optional[str] = None) -> Dict[str, Any]:
        return await logged_write(ctx, "answer_chief", lambda: _hold_answer(
            ctx, "answer_chief", chief_answers.chief_hold(ctx.fetch, item, choice, text)),
            text_length=len(text or ""), request={"item": item, "choice": choice, "text": text})


def register_memory_writes(server: MCPServer, ctx: WriteContext) -> None:
    """``remember`` and ``forget``: each changes what every later voice
    conversation hears, so each is held for read-back like a stop."""
    readback = ("Nothing is saved yet: read the summary back to the owner and call confirm_action only if "
                "they say yes.")

    @server.tool(description=("Keep a standing note for every voice assistant, heard at the start of every "
                              "later conversation: a naming, a preference or a fact the owner asks you to "
                              "remember. " + readback),
                 annotations=WRITE)
    async def remember(text: str) -> Dict[str, Any]:
        def body() -> Dict[str, Any]:
            plan = memory.remember_hold(text, ctx.memory_path)
            return _held(ctx, memory.REMEMBER, plan["arguments"], plan["summary"])
        return await logged_write(ctx, memory.REMEMBER, body, text_length=len(text or ""),
                                  request={"text": text})

    @server.tool(description=("Drop one of the owner's standing notes: note is its number from recall, or "
                              "words only that note holds. " + readback),
                 annotations=WRITE)
    async def forget(note: str) -> Dict[str, Any]:
        def body() -> Dict[str, Any]:
            plan = memory.forget_hold(note, ctx.memory_path)
            return _held(ctx, memory.FORGET, plan["arguments"], plan["summary"])
        return await logged_write(ctx, memory.FORGET, body, request={"note": note})

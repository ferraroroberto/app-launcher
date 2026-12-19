"""The voice connector's write tools on one vendor's MCP server.

Every write passes the same gate, in this order, before its body runs:

1. the armed window (:mod:`src.voice_connector.armed`): outside it the tool
   answers "not armed" and calls no launcher route;
2. the rate limit (:class:`src.voice_connector.guards.RateLimit`);
3. the tool's own refusals (secret or destructive text), then its one launcher
   write. ``stop_session``, a ``yolo`` dispatch and the four answer tools
   only hold the action; a second call, ``confirm_action``, carries it out.
   An app domain's write (:mod:`.domain_tools`) is held the same way, and
   so are ``remember`` and ``forget`` (:mod:`src.voice_connector.memory`).
   ``confirm_all`` carries out every held routine owner-check answer at
   once while batching is on (:mod:`src.voice_connector.batching`).

``turn_off_batching`` is the one write outside the gate: it only takes power
away, so the owner can always reach it, armed or not.

Each call is one line in the call log with its action, verdict, arguments and
answer. A delivered ``send_message`` then waits for the session's reply, up
to the reply timeout setting, and answers with it. The whole call, the
launcher's wait for a booting session included, stays inside
:data:`~src.voice_connector.config.CALL_BUDGET_S`.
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

from src.voice_connector import (
    armed,
    batching,
    board_writes,
    chief_answers,
    domains,
    memory,
    prompt_answers,
    reading,
    starting,
    steering,
)
from src.voice_connector.answers import VoiceToolError
from src.voice_connector.app_capabilities import DomainSource
from src.voice_connector.call_log import CallLog
from src.voice_connector.config import CALL_BUDGET_S, REPLY_TIMEOUT_DEFAULT_S
from src.voice_connector.guards import SLOW_DOWN, RateLimit, ReadBack, Refused
from src.voice_connector.launcher import Fetch, Post

logger = logging.getLogger(__name__)

_WRITE = ToolAnnotations(read_only_hint=False, destructive_hint=False, idempotent_hint=False, open_world_hint=False)
_HELD = ToolAnnotations(read_only_hint=False, destructive_hint=True, idempotent_hint=False, open_world_hint=False)
#: What a send keeps of the call budget for one poll of the reply after its
#: write, so even a send that waited long on a booting session answers in time.
_WAIT_FLOOR_S = 2.0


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
    # How long a delivered send waits for the session's reply (the setting).
    reply_timeout_s: float = REPLY_TIMEOUT_DEFAULT_S
    # Whether that wait also reports the session's status steps (the setting).
    show_steps: bool = False
    # The app domains switched on, by name: their tools and their held writes.
    domains: Mapping[str, DomainSource] = field(default_factory=dict)
    # Settings > Chief > Batch confirm by voice, read live on every call.
    batching_on: Callable[[], bool] = batching.enabled
    # The owner's standing notes file; ``None`` is the live one.
    memory_path: Optional[Path] = None
    # Where the next wait on a session picks up; shared with wait_for_reply.
    resume: reading.ResumePoints = field(default_factory=reading.ResumePoints)
    # The clock and sleep the send's reply wait runs on (tests pass fakes).
    clock: Callable[[], float] = time.monotonic
    sleep: Callable[[float], Awaitable[None]] = anyio.sleep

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
    is the probe (docs/voice-connector.md, "Intermediate steps"). The steps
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
    then: Optional[Callable[[Dict[str, Any]], Awaitable[Dict[str, Any]]]] = None,
    gated: bool = True,
    answer_by: Optional[float] = None,
    overdue: Optional[Callable[[], Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """Gate one write, run it off the event loop, and log it with its
    arguments (``request``) and its answer. A body's answer may carry
    ``verdict`` and ``action`` for the log; both are taken out of what the
    voice model hears. ``then`` extends a successful answer before it is
    logged, as a send's wait for the reply does. ``gated=False`` skips the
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
        if then is not None:
            result = await then(result)
        response = result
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


def _confirmed(ctx: WriteContext, confirm_id: str) -> Dict[str, Any]:
    """Carry out one held action, once."""
    return _carry_out(ctx, ctx.readback.take(ctx.vendor, confirm_id))


def _carry_out(ctx: WriteContext, held: Any) -> Dict[str, Any]:
    args = held.arguments
    if held.tool == "stop_session":
        result = steering.stop_session(ctx.post, args["session_id"], args["short"], args["name"])
    elif held.tool == "dispatch_issue":
        result = board_writes.dispatch_issue(ctx.post, args["repo"], args["number"], args["mode"])
    elif held.tool in _ANSWER_SENDS:
        result = _ANSWER_SENDS[held.tool](ctx.fetch, ctx.post, args)
    elif held.tool in (memory.REMEMBER, memory.FORGET):
        result = memory.carry_out(held.tool, args, ctx.memory_path)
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


def _log_late_send(ctx: WriteContext, began: float, request: Dict[str, Any], result: Dict[str, Any]) -> None:
    """The outcome of a send the call answered before it finished: its own
    call-log line, and where the next wait_for_reply on it starts reading."""
    target = result.pop(steering.TARGET, None)
    start = result.pop(steering.WAIT_FROM, None)
    verdict = str(result.pop("verdict", "") or "ok")
    if target is not None and result.get("delivery") == steering.DELIVERED:
        ctx.resume.keep(target.session_id, start, ctx.clock(), if_none=True)
    logger.info(f"ℹ️ voice connector {ctx.vendor} send_message: finished after its call answered: {verdict}")
    ctx.call_log.record(vendor=ctx.vendor, tool="send_message", verdict=f"late:{verdict}",
                        duration_ms=(ctx.clock() - began) * 1000, session=str(result.get("session") or ""),
                        action="send_message", request=request, response=result)


async def _wait_for_the_reply(ctx: WriteContext, mcp_ctx: Context, result: Dict[str, Any],
                              began: Optional[float] = None) -> Dict[str, Any]:
    """A delivered send waits, up to the reply timeout setting and what is
    left of the call budget since ``began``, for the session's reply and
    answers with it, so the owner need not ask again. A queued or unconfirmed
    send does not wait: the turn that ends next is not the one answering this
    message. The send has happened either way, so a failed wait is reported in
    ``reply``, never as the tool's error."""
    target = result.pop(steering.TARGET, None)
    start = result.pop(steering.WAIT_FROM, None)
    if target is None or result.get("delivery") != steering.DELIVERED:
        return result
    left = CALL_BUDGET_S - (ctx.clock() - began) if began is not None else CALL_BUDGET_S
    try:
        reply = await reading.wait_after(ctx.fetch, target, start, max(0.0, min(ctx.reply_timeout_s, left)),
                                         steps=ctx.show_steps, caller_gone=caller_gone(mcp_ctx),
                                         on_step=step_reporter(mcp_ctx, ctx.vendor, "send_message"),
                                         sleep=ctx.sleep, clock=ctx.clock)
    except VoiceToolError as exc:
        return {**result, "reply": {"message": str(exc)}}
    if reply.get("timed_out"):
        ctx.resume.keep(target.session_id, reply.get("cursor"), ctx.clock())
        # The send's own message is what the assistant speaks first, so it says what to do next.
        result = {**result, "message": f"{result.get('message', '')} {steering.KEEP_LISTENING}".strip()}
    return {**result, "reply": steering.reply_part(reply, ctx.reply_timeout_s)}


async def send_and_wait(ctx: WriteContext, mcp_ctx: Context, session: str, text: str) -> Dict[str, Any]:
    """``send_message``'s body: the send, then the wait for its reply, inside
    :data:`CALL_BUDGET_S`. A send still in the launcher's wait for a booting
    session near the budget's end is answered as still getting ready; it
    goes in once when the session is, and its own outcome is logged then."""
    began = ctx.clock()
    request = {"session": session, "text": text}
    late = _LateSend()

    def body() -> Dict[str, Any]:
        result = steering.send_message(ctx.fetch, ctx.post, ctx.vendor, session, text)
        if late.finished(result):
            _log_late_send(ctx, began, request, dict(result))
        return result

    def overdue() -> Dict[str, Any]:
        return late.give_up() or steering.still_getting_ready(session)

    async def wait(result: Dict[str, Any]) -> Dict[str, Any]:
        return await _wait_for_the_reply(ctx, mcp_ctx, result, began)

    return await logged_write(ctx, "send_message", body, text_length=len(text or ""), request=request,
                              then=wait, answer_by=CALL_BUDGET_S - _WAIT_FLOOR_S, overdue=overdue)


def register_session_writes(server: MCPServer, ctx: WriteContext) -> None:
    """``send_message`` and the tools that open sessions."""

    @server.tool(description=("Send a message to a session, or to chief, under a tag saying it was spoken by "
                              "voice. Answers delivered, queued, unconfirmed or failed; never resend on your own. "
                              "A delivered message waits for the session's reply and answers with it in reply; if reply says "
                              "it is still working, tell the owner the progress and call wait_for_reply next, "
                              "again and again until it finishes."),
                 annotations=_WRITE)
    async def send_message(session: str, text: str, mcp_ctx: Context) -> Dict[str, Any]:
        return await send_and_wait(ctx, mcp_ctx, session, text)

    @server.tool(description=("Start a coding session in a project. agent is claude (default), codex, "
                              "antigravity, copilot, pi or grok; model and effort are optional."),
                 annotations=_WRITE)
    async def start_session(project: str, agent: Optional[str] = None, model: Optional[str] = None,
                            effort: Optional[str] = None) -> Dict[str, Any]:
        return await logged_write(ctx, "start_session", lambda: starting.start_session(
            ctx.fetch, ctx.post, project, agent, model, effort),
            request={"project": project, "agent": agent, "model": model, "effort": effort})

    @server.tool(description=("Start a Claude session resumed on one of a project's past conversations; name "
                              "it by its number from list_past_conversations or by its title."),
                 annotations=_WRITE)
    async def resume_session(project: str, conversation: str) -> Dict[str, Any]:
        return await logged_write(ctx, "resume_session", lambda: starting.resume_session(
            ctx.fetch, ctx.post, project, conversation),
            request={"project": project, "conversation": conversation})

    @server.tool(description="Make sure the chief is running; a running chief is kept as it is.",
                 annotations=_WRITE)
    async def start_chief() -> Dict[str, Any]:
        return await logged_write(ctx, "start_chief", lambda: starting.start_chief(ctx.post), request={})

    @server.tool(description="Start a new Life OS conversation in a skill, optionally on a chosen model.",
                 annotations=_WRITE)
    async def new_conversation(skill: str, model: Optional[str] = None) -> Dict[str, Any]:
        return await logged_write(ctx, "new_conversation", lambda: starting.new_conversation(
            ctx.fetch, ctx.post, skill, model), request={"skill": skill, "model": model})

    @server.tool(description=("Resume a Life OS conversation by its number or title from list_conversations, "
                              "or the newest one when none is named. One already open answers with its session."),
                 annotations=_WRITE)
    async def resume_conversation(skill: str, conversation: Optional[str] = None) -> Dict[str, Any]:
        return await logged_write(ctx, "resume_conversation", lambda: starting.resume_conversation(
            ctx.fetch, ctx.post, skill, conversation),
            request={"skill": skill, "conversation": conversation})


def register_steer_writes(server: MCPServer, ctx: WriteContext) -> None:
    """Rename, model, stop, the Board's issue tools and ``confirm_action``."""

    @server.tool(description="Rename a session, as its menu does.", annotations=_WRITE)
    async def rename_session(session: str, title: str) -> Dict[str, Any]:
        return await logged_write(ctx, "rename_session", lambda: steering.rename_session(
            ctx.fetch, ctx.post, session, title), text_length=len(title or ""),
            request={"session": session, "title": title})

    @server.tool(description="Switch a session's model, for example opus or sonnet, as its model chip does.",
                 annotations=_WRITE)
    async def switch_model(session: str, model: str) -> Dict[str, Any]:
        return await logged_write(ctx, "switch_model", lambda: steering.switch_model(
            ctx.fetch, ctx.post, session, model), request={"session": session, "model": model})

    @server.tool(description=("Stop a session cleanly (it can be resumed). Nothing happens yet: read the summary "
                              "back to the owner and call confirm_action only if they say yes."),
                 annotations=_HELD)
    async def stop_session(session: str) -> Dict[str, Any]:
        def body() -> Dict[str, Any]:
            plan = steering.stop_summary(ctx.fetch, session)
            return _held(ctx, "stop_session", plan["arguments"], plan["summary"], plan["session"])
        return await logged_write(ctx, "stop_session", body, request={"session": session})

    @server.tool(description=("Start work on a GitHub issue as the Board's dispatch bar does; mode is start or "
                              "yolo. A yolo dispatch waits for confirm_action after the owner hears it read back."),
                 annotations=_HELD)
    async def dispatch_issue(repo: str, number: int, mode: str = "start") -> Dict[str, Any]:
        def body() -> Dict[str, Any]:
            args = board_writes.dispatch_args(repo, number, mode)
            if args["mode"] == "yolo":
                return _held(ctx, "dispatch_issue", args, board_writes.dispatch_summary(args))
            return board_writes.dispatch_issue(ctx.post, args["repo"], args["number"], args["mode"])
        return await logged_write(ctx, "dispatch_issue", body,
                                  request={"repo": repo, "number": number, "mode": mode})

    @server.tool(description="File a GitHub issue in a repository; it starts nothing.", annotations=_WRITE)
    async def file_issue(repo: str, title: str, body: str = "") -> Dict[str, Any]:
        return await logged_write(ctx, "file_issue", lambda: board_writes.file_issue(
            ctx.post, repo, title, body), text_length=len(title or "") + len(body or ""),
            request={"repo": repo, "title": title, "body": body})

    @server.tool(description=("Carry out an action held for read-back (a stop, a yolo dispatch, an answer or a note), "
                              "after the owner said yes. Each confirm id works once, within a minute."),
                 annotations=_HELD)
    async def confirm_action(confirm_id: str) -> Dict[str, Any]:
        return await logged_write(ctx, "confirm_action", lambda: _confirmed(ctx, confirm_id),
                                  request={"confirm_id": confirm_id})


def register_batch_writes(server: MCPServer, ctx: WriteContext) -> None:
    """``confirm_all`` and ``turn_off_batching``, the same on every vendor path."""

    @server.tool(description=("Carry out, together, every routine owner-check answer (Validated, Done or "
                              "Pending) held for read-back, after the owner heard them read back as one list "
                              "and said confirm. Anything else still needs confirm_action with its own id."),
                 annotations=_HELD)
    async def confirm_all() -> Dict[str, Any]:
        return await logged_write(ctx, "confirm_all", lambda: _confirm_batch(ctx), request={})

    @server.tool(description=("Turn batch confirm off at once, when the owner asks to stop confirming answers "
                              "together. It cannot turn batching on; the owner does that in Settings."),
                 annotations=_WRITE)
    async def turn_off_batching() -> Dict[str, Any]:
        return await logged_write(ctx, "turn_off_batching", lambda: batching.turn_off(ctx.post),
                                  request={}, gated=False)


def register_answer_writes(server: MCPServer, ctx: WriteContext) -> None:
    """The four answer tools. Each reads the prompt and holds the exact
    answer for read-back; ``confirm_action`` sends it."""
    readback = ("Nothing is sent yet: read the summary back to the owner and call confirm_action only if "
                "they say yes.")

    @server.tool(description=("Answer the question a session waits on: choice is an option's number or "
                              "label, text the answer in the owner's own words. " + readback),
                 annotations=_HELD)
    async def answer_question(session: str, choice: Optional[str] = None,
                              text: Optional[str] = None) -> Dict[str, Any]:
        return await logged_write(ctx, "answer_question", lambda: _hold_answer(
            ctx, "answer_question", prompt_answers.question_hold(ctx.fetch, session, choice, text)),
            text_length=len(text or ""), request={"session": session, "choice": choice, "text": text})

    @server.tool(description=("Answer a session's plan prompt: option is the option's number or label; "
                              "feedback sends the plan back with what to change. " + readback),
                 annotations=_HELD)
    async def answer_plan(session: str, option: Optional[str] = None,
                          feedback: Optional[str] = None) -> Dict[str, Any]:
        return await logged_write(ctx, "answer_plan", lambda: _hold_answer(
            ctx, "answer_plan", prompt_answers.plan_hold(ctx.fetch, session, option, feedback)),
            text_length=len(feedback or ""), request={"session": session, "option": option, "feedback": feedback})

    @server.tool(description=("Answer a permission prompt on one of the owner's own sessions or a Telegram channel session: answer is "
                              "allow (once) or deny. " + readback),
                 annotations=_HELD)
    async def answer_permission(session: str, answer: str) -> Dict[str, Any]:
        return await logged_write(ctx, "answer_permission", lambda: _hold_answer(
            ctx, "answer_permission", prompt_answers.permission_hold(ctx.fetch, session, answer)),
            request={"session": session, "answer": answer})

    @server.tool(description=("Answer one of the chief's questions (item is its number in "
                              "list_pending_prompts' chief questions) or an owner check (item is its repo#number), "
                              "as the Board's answer sheet does. choice is an option, text the owner's words. "
                              + readback),
                 annotations=_HELD)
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
                 annotations=_HELD)
    async def remember(text: str) -> Dict[str, Any]:
        def body() -> Dict[str, Any]:
            plan = memory.remember_hold(text, ctx.memory_path)
            return _held(ctx, memory.REMEMBER, plan["arguments"], plan["summary"])
        return await logged_write(ctx, memory.REMEMBER, body, text_length=len(text or ""),
                                  request={"text": text})

    @server.tool(description=("Drop one of the owner's standing notes: note is its number from recall, or "
                              "words only that note holds. " + readback),
                 annotations=_HELD)
    async def forget(note: str) -> Dict[str, Any]:
        def body() -> Dict[str, Any]:
            plan = memory.forget_hold(note, ctx.memory_path)
            return _held(ctx, memory.FORGET, plan["arguments"], plan["summary"])
        return await logged_write(ctx, memory.FORGET, body, request={"note": note})

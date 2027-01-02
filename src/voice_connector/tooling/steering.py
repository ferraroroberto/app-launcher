"""The write tools that act on a live session: ``send_message``,
``stop_session``, ``rename_session``, ``switch_model``, ``compact_session`` and
``compact_and_quit``.

Each wraps one launcher route (``/api/claude-code/sessions/{sid}/input``,
``/stop``, ``/rename``, ``/model``, ``/compact-and-quit``). A send is made once: whatever its
verdict, it is reported and never resent, because a resent steer can run a
shipping command twice. The one exception is the launcher's own bare Enter for
a submit a booting session dropped: the send asks for it (``await_ready``) and
the launcher never retypes the text.
"""

from __future__ import annotations

import secrets
from typing import Any, Dict

from src.agents import AGENTS
from src.board.cards import answer_jobs
from src.voice_connector.answers import (
    SESSION_ENDED,
    SESSIONS_UNREADABLE,
    VoiceToolError,
    clip,
    refused,
    write,
)
from src.voice_connector.guard.guards import refusal, tagged
from src.voice_connector.launcher import Fetch, LauncherError, Post, WriteOutcomeUnknown
from src.voice_connector.tooling import reading, sessions

SESSIONS = "/api/claude-code/sessions"

# The delivery words, as the call log and the reply carry them.
DELIVERED = "delivered"
QUEUED = "queued"
UNCONFIRMED = "unconfirmed"
FAILED = "failed"
#: Still in the launcher's wait for a booting session when the call had to answer.
PENDING = "pending"
#: The input route's reason when the text is in the box and no turn began
#: (app/webapp/session_delivery.py); the call log keeps it as the verdict.
NOT_STARTED = "not_started"

#: Keys a send hands its tool for the wait on the reply that follows it; the
#: tool takes them out before anything is spoken or logged.
TARGET = "_target"
WAIT_FROM = "_wait_from"
#: Ends a delivered send's message: its answer never carries the reply, so the
#: assistant has to ask for it.
HEAR_THE_REPLY = "Tell the owner it was sent, then call wait_for_reply for this session to hear the reply."

# A title longer than this is not a name; the Coding tab shows far less.
_TITLE_CAP = 80


def _failure(status: int, detail: str) -> str:
    """The input route's failure reason, read from its status and detail
    (the session-host's own wording, ``app/webapp/session_host/server.py``)."""
    text = detail.lower()
    if status == 409 and "not accepting input" in text:
        return "dropped"
    if status == 409 and "discarded message" in text:
        return "discard_pending"
    if status == 502 and "never echoed" in text:
        return "not_ingested"
    if status == 502 and "console input failed" in text:
        return "console_failed"
    return "error"


_FAILED_WORDS = {
    "not_ingested": "Not delivered: {name} never showed the message, so nothing was submitted. Its screen may be waiting on a dialog.",
    "dropped": "Not delivered: {name} had already exited.",
    "console_failed": "Not delivered: typing into {name}'s console window failed.",
    "discard_pending": "Not delivered: {name} is still clearing a discarded message. Try again in a moment.",
    "error": "Not delivered: the launcher could not send it to {name}.",
}


def verdict_of(status: int, body: Dict[str, Any]) -> str:
    """The delivery word for a 2xx input answer: ``ok`` is delivered,
    ``deferred`` (HTTP 202) queued, and anything else unconfirmed."""
    reason = str(body.get("reason") or "")
    if reason == "ok":
        return DELIVERED
    if reason == "deferred" or status == 202:
        return QUEUED
    return UNCONFIRMED


def send_message(fetch: Fetch, post: Post, vendor: str, session: str, text: str) -> Dict[str, Any]:
    """Send ``text`` to one session under the sender tag, once."""
    message = str(text or "").strip()
    if not message:
        raise VoiceToolError("Say what to send.")
    refused_text = refusal(message)
    if refused_text is not None:
        raise refused_text
    target = sessions.find(fetch, session)
    answer: Dict[str, Any] = {"session": target.short, "name": target.name}
    # Where the reply starts, read before the send so a fast reply is caught.
    try:
        wait_from = reading.start_cursor(fetch, target)
    except VoiceToolError:
        wait_from = None
    try:
        status, body = write(post, f"{SESSIONS}/{target.session_id}/input",
                             {"data": tagged(vendor, message), "submit": True, "await_ready": True})
    except LauncherError as exc:
        if exc.status == 404:
            raise VoiceToolError(SESSION_ENDED) from exc
        reason = _failure(exc.status, exc.detail)
        return {**answer, "delivery": FAILED, "verdict": f"{FAILED}:{reason}",
                "message": _FAILED_WORDS[reason].format(name=target.name)}
    except VoiceToolError as exc:
        if isinstance(exc.__cause__, WriteOutcomeUnknown):
            return {**answer, "delivery": UNCONFIRMED, "verdict": UNCONFIRMED,
                    "message": f"Sent to {target.name}, but the launcher did not answer. "
                               "Read its output before sending again."}
        raise
    delivery = verdict_of(status, body)
    words = {
        DELIVERED: f"Sent to {target.name}; it took the message. {HEAR_THE_REPLY}",
        QUEUED: f"{target.name} is busy, so the message is waiting and goes in when its turn ends.",
        UNCONFIRMED: f"Sent to {target.name}, but nothing confirmed it arrived. Read its output before sending again.",
    }
    verdict = delivery
    if body.get("reason") == NOT_STARTED:
        verdict = NOT_STARTED
        words[UNCONFIRMED] = (f"The message is in {target.name}'s input box but it did not start working on it, "
                              "even after a second Enter. Do not send it again: look at the session or press Enter there.")
    return {**answer, "delivery": delivery, "verdict": verdict, "message": words[delivery],
            TARGET: target, WAIT_FROM: wait_from}


def still_getting_ready(session: str) -> Dict[str, Any]:
    """A send's answer while the launcher still waits for the session to be
    ready: the message is on its way, once, and the reply is heard next."""
    return {"session": session, "delivery": PENDING, "verdict": PENDING,
            "message": ("The session is still getting ready, so the message goes in as soon as it can take it. "
                        "Do not send it again: tell the owner, then call wait_for_reply for this session.")}


def _compact_refusal(target: sessions.Session) -> str:
    """Why the session menu would not offer Compact here (``canCompact``,
    ``static/sessions/sessions.js``), or ``""`` when it would."""
    agent = AGENTS.get(str(target.row.get("agent") or "claude"))
    if agent is None or agent.id != "claude":
        return f"{target.name} is not a Claude session, so it cannot be compacted."
    if target.row.get("kind") == "remote" and not agent.console_input:
        return f"{target.name} takes no typed messages, so it cannot be compacted."
    return ""


def compact_session(fetch: Fetch, post: Post, session: str) -> Dict[str, Any]:
    """Send the bare ``/compact`` once, as the session menu's Compact does:
    a sender tag would make it a message instead of a command."""
    target = sessions.find(fetch, session)
    reason = _compact_refusal(target)
    if reason:
        raise VoiceToolError(reason)
    answer: Dict[str, Any] = {"session": target.short, "name": target.name}
    unconfirmed = (f"Sent compact to {target.name}, but nothing confirmed it. "
                   "Read its output before asking again.")
    try:
        status, body = write(post, f"{SESSIONS}/{target.session_id}/input",
                             {"data": "/compact", "submit": True})
    except LauncherError as exc:
        if exc.status == 404:
            raise VoiceToolError(SESSION_ENDED) from exc
        failure = _failure(exc.status, exc.detail)
        return {**answer, "delivery": FAILED, "verdict": f"{FAILED}:{failure}",
                "message": _FAILED_WORDS[failure].format(name=target.name)}
    except VoiceToolError as exc:
        if isinstance(exc.__cause__, WriteOutcomeUnknown):
            return {**answer, "delivery": UNCONFIRMED, "verdict": UNCONFIRMED, "message": unconfirmed}
        raise
    if body.get("submit_state") == "not_submitted":
        return {**answer, "delivery": FAILED, "verdict": f"{FAILED}:not_submitted",
                "message": f"Not compacted: the command is in {target.name}'s input box but Enter was never sent."}
    delivery = verdict_of(status, body)
    words = {
        DELIVERED: f"Compacting {target.name}; it took the command.",
        QUEUED: f"{target.name} is busy, so the compact is waiting and runs when its turn ends.",
        UNCONFIRMED: unconfirmed,
    }
    return {**answer, "delivery": delivery, "verdict": delivery, "message": words[delivery]}


def stop_summary(fetch: Fetch, session: str) -> Dict[str, Any]:
    """What a stop will do, for the read-back; nothing is stopped."""
    target = sessions.find(fetch, session)
    return {
        "arguments": {"session_id": target.session_id, "short": target.short, "name": target.name},
        "session": target.short,
        "summary": (f"Stop {target.name}, short id {target.short}: it quits cleanly and its "
                    "conversation can be resumed later."),
    }


def stop_session(post: Post, session_id: str, short: str, name: str) -> Dict[str, Any]:
    """Quit one session. The mode is always ``quit``: never interrupt or kill."""
    try:
        write(post, f"{SESSIONS}/{session_id}/stop", {"mode": "quit"})
    except LauncherError as exc:
        if exc.status in (404, 409):
            raise VoiceToolError(SESSION_ENDED) from exc
        raise refused(exc) from exc
    return {"session": short, "name": name, "message": f"Stopped {name}."}


def compact_and_quit_summary(fetch: Fetch, session: str) -> Dict[str, Any]:
    """What Compact and quit will do, for the read-back; nothing is sent."""
    target = sessions.find(fetch, session)
    return {
        "arguments": {"session_id": target.session_id, "short": target.short, "name": target.name},
        "session": target.short,
        "summary": (f"Compact and then quit {target.name}, short id {target.short}: it compacts, then "
                    "quits cleanly and can be resumed."),
    }


def compact_and_quit(post: Post, session_id: str, short: str, name: str) -> Dict[str, Any]:
    """Ask the launcher's Compact and quit route, once. The route owns which
    sessions may be quit and quits only after the compaction is recorded, so
    nothing here calls the stop route."""
    answer: Dict[str, Any] = {"session": short, "name": name}
    try:
        write(post, f"{SESSIONS}/{session_id}/compact-and-quit", {})
    except LauncherError as exc:
        if exc.status == 404:
            raise VoiceToolError(SESSION_ENDED) from exc
        if exc.status == 503:
            raise VoiceToolError(f"Nothing was done. {SESSIONS_UNREADABLE}") from exc
        failure = _failure(exc.status, exc.detail)
        if failure != "error":
            raise VoiceToolError(_FAILED_WORDS[failure].format(name=name)) from exc
        reason = clip(exc.detail, 200).rstrip(".")
        raise VoiceToolError(f"Compact and quit failed for {name}: {reason}. It was not quit.") from exc
    except VoiceToolError as exc:
        if isinstance(exc.__cause__, WriteOutcomeUnknown):
            return {**answer, "delivery": UNCONFIRMED, "verdict": UNCONFIRMED,
                    "message": (f"Asked to compact and quit {name}, but the launcher did not answer. "
                                "Check the session before asking again.")}
        raise
    return {**answer, "delivery": DELIVERED, "verdict": DELIVERED,
            "message": (f"Sent compact to {name}. It quits once the compaction is done, and can be resumed; "
                        "if the compaction fails it keeps running.")}


def rename_session(fetch: Fetch, post: Post, session: str, title: str) -> Dict[str, Any]:
    name = " ".join(str(title or "").split())
    if not name:
        raise VoiceToolError("Say the new name.")
    if len(name) > _TITLE_CAP:
        raise VoiceToolError(f"That name is too long; keep it under {_TITLE_CAP} characters.")
    refused_text = refusal(name, steer=False)
    if refused_text is not None:
        raise refused_text
    target = sessions.find(fetch, session)
    try:
        write(post, f"{SESSIONS}/{target.session_id}/rename", {"title": name})
    except LauncherError as exc:
        if exc.status in (404, 409):
            raise VoiceToolError(SESSION_ENDED) from exc
        raise refused(exc) from exc
    return {"session": target.short, "name": name, "message": f"Renamed {target.short} to {name}."}


def switch_model(fetch: Fetch, post: Post, session: str, model: str) -> Dict[str, Any]:
    """Switch a live session's model, as the Chat model chip does; the switch
    finishes in the background and the session's row reports it."""
    value = " ".join(str(model or "").split()).lower()
    if not value:
        raise VoiceToolError("Say which model.")
    target = sessions.find(fetch, session)
    # The route takes a job key per request; the connector's own is one-off.
    key = f"voice-{secrets.token_hex(6)}"
    try:
        _status, body = write(post, f"{SESSIONS}/{target.session_id}/model", {"model": value, "key": key})
    except LauncherError as exc:
        if exc.status == 400:
            raise VoiceToolError(f"That model cannot be used there: {clip(exc.detail, 160)}.") from exc
        if exc.status == 409:
            raise VoiceToolError(f"The model was not switched: {clip(exc.detail, 160)}.") from exc
        raise refused(exc) from exc
    state = str((body.get("job") or {}).get("state") or "")
    return {
        "session": target.short,
        "name": target.name,
        "model": value,
        "message": (f"Switching {target.name} to {value}; it confirms once the agent reports the new model."
                    if state in ("", answer_jobs.RECEIVED, answer_jobs.RUNNING) else f"Model switch for {target.name}: {state}."),
    }

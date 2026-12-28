"""The answer tools for a prompt a session waits on: ``answer_question``,
``answer_questions`` (a round of several), ``answer_plan`` and ``answer_permission``.

Each runs in two halves. The ``*_hold`` half reads the prompt as the launcher
sees it now and works out the exact answer; it sends nothing, and its summary
is what the voice model reads back. The ``*_send`` half runs from
``confirm_action``: it reads the prompt again, sends only when it is still the
one read out, and maps the route's refusals to spoken sentences.

The routes are the Chat pane's and the Board card's own
(``app/webapp/routers/sessions/session_screen.py``,
``app/webapp/routers/sessions/session_permission/``), which check the prompt again at
send time themselves; the re-read here only tells "already answered" from
"changed" before that.
"""

from __future__ import annotations

import time
from typing import Any, Dict, List

from src.voice_connector.answers import (
    SESSION_ENDED,
    SESSIONS_UNREADABLE,
    VoiceToolError,
    choose,
    clip,
    cut_middle,
    options_list,
    read,
    refused,
    write,
)
from src.voice_connector.guard.guards import refusal
from src.voice_connector.launcher import Fetch, LauncherError, Post
from src.voice_connector.tooling import sessions
from src.voice_connector.tooling.sessions import QUESTION_TURNS, Session
from src.voice_connector.tooling.waiting_items import (
    pending_questions,
    question_answered,
    recommended_index,
    round_questions,
)

SESSIONS = "/api/claude-code/sessions"

#: How much of a permission prompt's command is spoken; the screen has all of it.
PERMISSION_TEXT_CAP = 240

UNCONFIRMED = "unconfirmed"

#: How long a round's next call is given to come up on the terminal once the
#: one before it is answered: the agent writes the result, then the terminal
#: asks the next. Polls of :data:`SETTLE_S` seconds.
SETTLE_POLLS = 20
SETTLE_S = 0.5


def _changed(name: str) -> VoiceToolError:
    return VoiceToolError(f"The prompt in {name} changed since it was read out, so nothing was sent. "
                          "Ask what is waiting again.")


def _answered(name: str) -> VoiceToolError:
    return VoiceToolError(f"That prompt in {name} was already answered, so nothing was sent.")


class NothingWaiting(VoiceToolError):
    """The session shows no prompt of that kind: at confirm time, one that
    was answered since the read-back."""


def _nothing(name: str, what: str) -> NothingWaiting:
    return NothingWaiting(f"{name} is not waiting on {what}, so nothing was sent.")


def _sent(target: Session, what: str) -> Dict[str, Any]:
    return {"session": target.short, "name": target.name, "delivery": UNCONFIRMED, "verdict": UNCONFIRMED,
            "message": f"Sent the {what} to {target.name}. Read its output to hear what it did next."}


def _free_text(text: Any) -> str:
    """The owner's own words for an answer, checked as a steer is."""
    words = " ".join(str(text or "").split())
    if words:
        refused_text = refusal(words)
        if refused_text is not None:
            raise refused_text
    return words


def _send_refused(exc: LauncherError, name: str) -> VoiceToolError:
    """An answer route's error status, spoken."""
    if exc.status == 409 and "no longer running" in exc.detail.lower():
        return VoiceToolError(SESSION_ENDED)
    if exc.status == 409 and "another question first" in exc.detail.lower():
        return VoiceToolError(f"{name}'s terminal is showing another question first, so this one cannot be "
                              "answered yet. Nothing was sent.")
    if exc.status == 409:
        return _changed(name)
    return refused(exc)


def _hold(target: Session, summary: str, **arguments: Any) -> Dict[str, Any]:
    return {"arguments": {"session_id": target.session_id, **arguments},
            "session": target.short, "summary": summary}


# --------------------------------------------------------------- question


def _label(option: Any) -> str:
    return str((option.get("label") if isinstance(option, dict) else option) or "")


def _questions(fetch: Fetch, target: Session) -> tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """``(entries, waiting)``: the transcript's newest entries and the question
    calls waiting for their answers, oldest first (the terminal's order)."""
    body = read(fetch, f"{SESSIONS}/{target.session_id}/transcript", {"limit": QUESTION_TURNS})
    if not body.get("available"):
        reason = body.get("reason")
        if reason == "session_not_found":
            raise VoiceToolError(SESSION_ENDED)
        if reason == "session_host_unreachable":
            raise VoiceToolError(SESSIONS_UNREADABLE)
        raise VoiceToolError(f"The launcher cannot read {target.name}'s questions, so nothing was sent.")
    entries = [e for e in body.get("entries") or [] if isinstance(e, dict)]
    return entries, pending_questions(entries)


def _question_answer(question: Dict[str, Any], choice: Any, text: str) -> tuple[Dict[str, Any], str]:
    """``(answer, said)``: the route's answer for one question, and the words
    the read-back uses for it."""
    labels = [_label(o) for o in question.get("options") or []]
    multi = bool(question.get("multiSelect"))
    picked = choose(labels, choice) if str(choice or "").strip() else None
    if picked is None and not text:
        raise VoiceToolError("Say which option, or the answer in your own words. "
                             f"The options are: {options_list(labels)}.")
    if picked is not None and text and not multi:
        raise VoiceToolError("That question takes one option or your own words, not both. Nothing was sent.")
    said = []
    answer: Dict[str, Any] = {}
    if picked is not None:
        answer = {"options": [picked + 1]} if multi else {"option": picked + 1}
        said.append(f"option {picked + 1}, {clip(labels[picked], 80)}")
    if text:
        answer["text"] = text
        said.append(f"in your words: {clip(text, 200)}")
    return answer, " and ".join(said)


def _several_waiting(target: Session, calls: List[Dict[str, Any]]) -> VoiceToolError:
    questions = round_questions(calls)
    groups = len(calls)
    return VoiceToolError(f"{target.name} asks {len(questions)} questions"
                          + (f", in {groups} groups," if groups > 1 else "")
                          + " at once: answer them with answer_questions. Nothing was sent.")


def question_hold(fetch: Fetch, session: str, choice: Any, text: Any) -> Dict[str, Any]:
    target = sessions.find(fetch, session)
    words = _free_text(text)
    _entries, calls = _questions(fetch, target)
    if not calls:
        raise _nothing(target.name, "a question")
    if len(calls) != 1 or len(calls[0]["questions"]) != 1:
        raise _several_waiting(target, calls)
    call = calls[0]
    question = call["questions"][0]
    answer, said = _question_answer(question, choice, words)
    summary = (f"Answer {target.name}, short id {target.short}. It asks: "
               f"{clip(question.get('question'), 200)} The answer: {said}.")
    return _hold(target, summary, short=target.short, name=target.name,
                 tool_use_id=str(call["call_id"]), answers=[answer])


def question_send(fetch: Fetch, post: Post, args: Dict[str, Any]) -> Dict[str, Any]:
    target = sessions.find(fetch, args["session_id"])
    entries, calls = _questions(fetch, target)
    if not calls or calls[0].get("call_id") != args["tool_use_id"]:
        asked = next((e for e in entries if e.get("call_id") == args["tool_use_id"]), None)
        raise _answered(target.name) if asked is not None and question_answered(entries, asked) else _changed(target.name)
    try:
        write(post, f"{SESSIONS}/{target.session_id}/answer",
              {"tool_use_id": args["tool_use_id"], "answers": args["answers"]})
    except LauncherError as exc:
        raise _send_refused(exc, target.name) from exc
    return _sent(target, "answer")


# ------------------------------------------------------ a round of questions

#: The word that takes a question's recommended option, said in place of a choice.
RECOMMENDED_WORDS = {"recommended", "the recommended", "the recommended one", "recommended one", "recommendation"}


def _round_answer(item: Dict[str, Any], entry: Dict[str, Any], by_default: bool) -> tuple[Dict[str, Any], str]:
    """``(answer, said)`` for one question of a round: the owner's choice or
    words, or the question's recommended option."""
    question = entry["question"]
    number = entry["number"]
    labels = [_label(o) for o in question.get("options") or []]
    choice = item.get("choice")
    text = _free_text(item.get("text"))
    wants_recommended = by_default or " ".join(str(choice or "").lower().split()) in RECOMMENDED_WORDS
    if wants_recommended:
        pick = recommended_index(question)
        if pick is None:
            raise VoiceToolError(f"Question {number} marks no single recommended option, so say its answer. "
                                 f"The options are: {options_list(labels)}. Nothing was sent.")
        choice, text = str(pick + 1), ""
    try:
        answer, said = _question_answer(question, choice, text)
    except VoiceToolError as exc:
        raise VoiceToolError(f"Question {number}: {exc}") from exc
    return answer, f"{number}: {clip(question.get('question'), 60)} {said}"


def _round_items(answers: Any, count: int) -> Dict[int, Dict[str, Any]]:
    """The owner's answers by question number; each names a question of the
    round once, and none is left to a guess."""
    if not isinstance(answers, list) or not all(isinstance(a, dict) for a in answers):
        raise VoiceToolError("Give the answers as a list, each with its question number and a choice or text. "
                             "Nothing was sent.")
    by_number: Dict[int, Dict[str, Any]] = {}
    for position, item in enumerate(answers, start=1):
        try:
            number = int(item.get("question", position))
        except (TypeError, ValueError):
            raise VoiceToolError(f"Answer {position} names no question number. Nothing was sent.") from None
        if not 1 <= number <= count:
            raise VoiceToolError(f"There is no question {number}; there are {count}. Nothing was sent.")
        if number in by_number:
            raise VoiceToolError(f"Question {number} is answered twice. Nothing was sent.")
        by_number[number] = item
    return by_number


def questions_hold(fetch: Fetch, session: str, answers: Any, rest_recommended: Any) -> Dict[str, Any]:
    target = sessions.find(fetch, session)
    _entries, calls = _questions(fetch, target)
    if not calls:
        raise _nothing(target.name, "a question")
    if len(calls) > 1 and calls[0].get("name") == "ask_user":
        raise VoiceToolError(f"{target.name} asks several questions at once and the launcher cannot tell which "
                             "one its terminal shows; answer them on screen. Nothing was sent.")
    questions = round_questions(calls)
    by_number = _round_items(answers or [], len(questions))
    missing = [q["number"] for q in questions if q["number"] not in by_number]
    if missing and rest_recommended is not True:
        raise VoiceToolError(f"There are {len(questions)} questions and {len(missing)} have no answer yet: "
                             f"{', '.join(str(n) for n in missing)}. Ask for them, or for the recommended ones. "
                             "Nothing was sent.")
    chosen: Dict[str, List[Dict[str, Any]]] = {}
    said: List[str] = []
    for entry in questions:
        answer, line = _round_answer(by_number.get(entry["number"], {}), entry, entry["number"] not in by_number)
        chosen.setdefault(entry["call_id"], []).append(answer)
        said.append(line)
    groups = len(calls)
    summary = (f"Answer {target.name}, short id {target.short}: {len(questions)} questions"
               + (f", in {groups} groups, sent in order" if groups > 1 else "") + ". " + "; ".join(said) + ".")
    return _hold(target, summary, short=target.short, name=target.name,
                 calls=[{"tool_use_id": str(c["call_id"]), "answers": chosen[str(c["call_id"])]} for c in calls])


def _next_comes_up(fetch: Fetch, target: Session, call_id: str) -> bool:
    """Whether the terminal now asks ``call_id`` first: the call before it has
    its result and the next question is up. Polled, bounded."""
    for _ in range(SETTLE_POLLS):
        _entries, calls = _questions(fetch, target)
        if calls and calls[0].get("call_id") == call_id:
            return True
        time.sleep(SETTLE_S)
    return False


def questions_send(fetch: Fetch, post: Post, args: Dict[str, Any]) -> Dict[str, Any]:
    target = sessions.find(fetch, args["session_id"])
    held = args["calls"]
    entries, calls = _questions(fetch, target)
    if [c.get("call_id") for c in calls] != [h["tool_use_id"] for h in held]:
        asked = [e for e in entries if e.get("call_id") in {h["tool_use_id"] for h in held}]
        gone = not calls and len(asked) == len(held) and all(question_answered(entries, e) for e in asked)
        raise _answered(target.name) if gone else _changed(target.name)
    for done, call in enumerate(held):
        if done and not _next_comes_up(fetch, target, call["tool_use_id"]):
            raise VoiceToolError(f"Sent {done} of {len(held)} groups to {target.name}; the next question did not "
                                 "come up on its terminal in time, so the rest was not sent. Ask what is "
                                 "waiting, then answer the rest.")
        try:
            write(post, f"{SESSIONS}/{target.session_id}/answer",
                  {"tool_use_id": call["tool_use_id"], "answers": call["answers"]})
        except LauncherError as exc:
            problem = _send_refused(exc, target.name)
            if done:
                raise VoiceToolError(f"Sent {done} of {len(held)} groups to {target.name}, then it stopped: "
                                     f"{problem}") from exc
            raise problem from exc
    return _sent(target, f"{sum(len(c['answers']) for c in held)} answers"
                 + (f", in {len(held)} groups, in order," if len(held) > 1 else ""))


# ------------------------------------------------------ plan and permission


def _screen_reason(target: Session, body: Dict[str, Any], what: str) -> None:
    """Why a screen route has no prompt to answer, spoken; nothing when it has one."""
    reason = body.get("reason")
    if reason == "session_not_found":
        raise VoiceToolError(SESSION_ENDED)
    if reason == "session_host_unreachable":
        raise VoiceToolError(SESSIONS_UNREADABLE)
    if reason == "not_owner":
        detail = clip(body.get("detail") or "that session is not one of yours", 160)
        raise VoiceToolError(f"The launcher refuses that: {detail}: only your own sessions and channel sessions are answered here. "
                             "Nothing was sent.")
    if reason == "detached":
        raise VoiceToolError(f"{target.name} is detached, so the launcher cannot read its screen. Answer it at "
                             "the PC console. Nothing was sent.")
    if reason in ("unsupported_agent", "no_screen"):
        raise VoiceToolError(f"The launcher cannot read {what} on {target.name}'s screen, so nothing was sent.")
    if not body.get("showing"):
        raise _nothing(target.name, what)


def _picker(fetch: Fetch, target: Session) -> Dict[str, Any]:
    picker = read(fetch, f"{SESSIONS}/{target.session_id}/plan-picker")
    _screen_reason(target, picker, "a plan")
    if not picker.get("answerable"):
        raise VoiceToolError(f"{target.name}'s plan picker is in the middle of an answer; finish it on screen. "
                             "Nothing was sent.")
    return picker


def plan_hold(fetch: Fetch, session: str, option: Any, feedback: Any) -> Dict[str, Any]:
    target = sessions.find(fetch, session)
    words = _free_text(feedback)
    picker = _picker(fetch, target)
    options = [o for o in picker.get("options") or [] if isinstance(o, dict)]
    if not str(option or "").strip() and words:
        chosen = next((o for o in options if o.get("kind") == "feedback"), None)
        if chosen is None:
            raise VoiceToolError("This plan picker has no option that takes feedback. Nothing was sent.")
    else:
        chosen = options[choose([str(o.get("label") or "") for o in options], option)]
    kind = chosen.get("kind")
    if kind == "feedback" and not words:
        raise VoiceToolError("Say what to change, to send the plan back with it. Nothing was sent.")
    if kind == "approve" and words:
        raise VoiceToolError("Feedback goes with the option that sends the plan back, not this one. "
                             "Nothing was sent.")
    if kind not in ("approve", "feedback"):
        raise VoiceToolError("That option can only be answered on screen. Nothing was sent.")
    label = str(chosen.get("label") or "")
    plan = clip(picker.get("plan") or "", 160)
    summary = (f"Answer the plan in {target.name}, short id {target.short}"
               + (f", the plan that starts: {plan}" if plan else "")
               + f". The answer: option {chosen.get('n')}, {clip(label, 80)}"
               + (f", with this feedback: {clip(words, 200)}" if words else "") + ".")
    return _hold(target, summary, short=target.short, name=target.name,
                 option=chosen.get("n"), label=label, feedback=words)


def plan_send(fetch: Fetch, post: Post, args: Dict[str, Any]) -> Dict[str, Any]:
    target = sessions.find(fetch, args["session_id"])
    try:
        picker = _picker(fetch, target)
    except NothingWaiting as exc:
        raise _answered(target.name) from exc
    now = next((o for o in picker.get("options") or [] if o.get("n") == args["option"]), None)
    if now is None or str(now.get("label") or "") != args["label"]:
        raise _changed(target.name)
    body: Dict[str, Any] = {"option": args["option"], "label": args["label"]}
    if args.get("feedback"):
        body["feedback"] = args["feedback"]
    try:
        write(post, f"{SESSIONS}/{target.session_id}/plan-answer", body)
    except LauncherError as exc:
        raise _send_refused(exc, target.name) from exc
    return _sent(target, "plan answer")


_ALLOW_WORDS = {"allow", "yes", "approve", "accept", "allow once"}
_DENY_WORDS = {"deny", "no", "refuse", "reject", "decline"}


def _permission(fetch: Fetch, target: Session) -> Dict[str, Any]:
    prompt = read(fetch, f"{SESSIONS}/{target.session_id}/permission-prompt")
    _screen_reason(target, prompt, "a permission prompt")
    if not prompt.get("recognised"):
        raise VoiceToolError(f"The launcher cannot read the permission prompt on {target.name}; answer it on "
                             "screen. Nothing was sent.")
    return prompt


def permission_hold(fetch: Fetch, session: str, answer: Any) -> Dict[str, Any]:
    word = " ".join(str(answer or "").split()).lower()
    if word in _ALLOW_WORDS:
        choice = "allow"
    elif word in _DENY_WORDS:
        choice = "deny"
    else:
        raise VoiceToolError("Say allow or deny. Nothing was sent.")
    target = sessions.find(fetch, session)
    prompt = _permission(fetch, target)
    chosen = prompt.get(choice) or {}
    title = str(prompt.get("title") or "")
    text = str(prompt.get("text") or "")
    spoken, cut = cut_middle(text, PERMISSION_TEXT_CAP)
    summary = (f"{'Allow' if choice == 'allow' else 'Deny'} once, in {target.name}, short id {target.short}: "
               f"{clip(title, 80)}" + (f": {spoken}" if spoken else "")
               + (". The rest is on screen." if cut else "."))
    return _hold(target, summary, short=target.short, name=target.name, answer=choice,
                 option=chosen.get("n"), label=str(chosen.get("label") or ""), title=title, text=text)


def permission_send(fetch: Fetch, post: Post, args: Dict[str, Any]) -> Dict[str, Any]:
    target = sessions.find(fetch, args["session_id"])
    try:
        prompt = _permission(fetch, target)
    except NothingWaiting as exc:
        raise _answered(target.name) from exc
    if (str(prompt.get("title") or ""), str(prompt.get("text") or "")) != (args["title"], args["text"]):
        raise _changed(target.name)
    body = {k: args[k] for k in ("answer", "option", "label", "title", "text")}
    try:
        write(post, f"{SESSIONS}/{target.session_id}/permission-answer", body)
    except LauncherError as exc:
        if exc.status == 403:
            raise VoiceToolError(f"The launcher refuses that: {clip(exc.detail, 200)}. Nothing was sent.") from exc
        raise _send_refused(exc, target.name) from exc
    return _sent(target, "permission answer")

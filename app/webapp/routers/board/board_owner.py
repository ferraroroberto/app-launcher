"""Owner checks and the answer sheet's answers: the Board's replies to work waiting on the owner.

    POST /api/board/ci/dismiss → record a red CI run the owner dealt with, so its
                                 card leaves the Board (Tailscale + passkey)
    POST /api/board/digest/read → the morning digest card was read: it leaves
                                 every device until the next morning (token-gated)
    POST /api/board/answers → store the answer sheet's owner-check answers and
                              its message to the chief, reply at once and do
                              the slow work after (Tailscale + passkey)
    POST /api/board/answers/{key}/retry → run a failed answer again
    POST /api/board/answers/{key}/dismiss → drop the row of a chief message
                              that never showed up in the chief's chat
    POST /api/board/proof/{repo}/{pr}/accept → the owner's "Looks fine" on the
                              proof judge's doubt on a Done row
    POST /api/board/proof/{repo}/{pr}/judge → judge one PR's proof now, before
                              merge, and store the verdict (loopback only)
    POST /api/board/chief/questions/{qid}/dismiss → remove a moot chief
                              question, no chief turn (``board_questions``)
    (File a fix on that doubt files through ``POST /api/board/issues/file``,
    which then calls :func:`answer_doubt_with_fix` here.)

The list itself rides ``GET /api/board`` as its ``owner_checks`` section, read
from :mod:`src.board.owner.owner_checks`'s cache, and the sent answers as its
``answer_jobs`` section, read from :mod:`src.board.cards.answer_jobs`;
``POST /api/board/github/refresh`` starts the owner checks' background refresh.
Mounted on ``board.router`` like :mod:`app.webapp.routers.board.board_chief`, so
``server.py`` still registers one Board router.

Writes reach GitHub with the owner's own ``gh`` account: Validated and Done
through fleet-config's ``owner_check clear``, a Problem as a plain comment.
Pending, Pause and Close write no GitHub state: a launcher mark, and the sheet's
message tells the chief.
Each answer is a job of its own, applied and reported on its own, so one failed
write never hides the ones that landed. A chief message its terminal did not
confirm is looked for in the chief's chat on later Board reads
(:func:`recheck_chief_sends`).
"""

from __future__ import annotations

import asyncio
import logging
from collections import Counter
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

from fastapi import APIRouter, HTTPException, Request

from app.webapp.route_pools import (
    BOARD_FILES,
    OUTBOUND,
    SESSION_FILES,
    SESSION_HOST,
    run_on,
)
from app.webapp.routers._helpers import audit_off_loop, maybe_json
from app.webapp.routers.board import board_questions
from app.webapp.routers.board.board_chief import _live_sessions_with_chief_label
from app.webapp.routers.sessions.session_transcript import history_path
from src import audit
from src.board import chief_receipt, morning_digest
from src.board.cards import answer_jobs
from src.board.ci import ci_dismissed, ci_runs
from src.board.owner import owner_checks
from src.board.proof import proof_judge, proof_verdicts
from src.chief import identity as chief_identity
from src.chief.events import fix_filed
from src.chief.planning import answers as chief_answers
from src.clients import github as github_client
from src.clients import session as session_client
from src.middleware import is_pc_itself
from src.webapp_config import WebappConfig

logger = logging.getLogger(__name__)
router = APIRouter()
# A moot chief question is removed rather than answered; mounted with the answers.
router.include_router(board_questions.router)

# Bounds one send's owner checks: a sheet lists one group, well under it.
_MAX_ANSWERS = 30
# Bounds each part of the chief message: a sheet's answers and Anything else
# with its attachment paths fit with room to spare.
_MAX_CHIEF_TEXT = 20000
# A long sheet arrives in several requests, each run by its own task, so the
# chief message waits for its owner checks to finish: a GitHub write takes
# seconds, and a stuck one never holds the message past this.
_OWNER_WAIT_S = 300.0


def _apply(cfg: WebappConfig, ans: Dict[str, Any]) -> Dict[str, Any]:
    def comment(repo: str, number: int, body: str) -> None:
        github_client.comment_issue(cfg.github_owner, repo, number, body)

    try:
        owner_checks.answer(cfg.fleet_config_dir, ans, comment=comment)
    except (owner_checks.OwnerCheckError, github_client.GhError, OSError) as exc:
        logger.warning("⚠️ owner check %s: %s not applied: %s", ans["ref"], ans["answer"], exc)
        # security-exempt: only the signed-in owner sees why their own answer did not save, and needs it to retry
        return {"ref": ans["ref"], "answer": ans["answer"], "ok": False, "error": str(exc)}
    return {"ref": ans["ref"], "answer": ans["answer"], "ok": True}


@router.post("/api/board/answers")
async def post_answers(request: Request) -> Dict[str, Any]:
    """Store the answer sheet's answers and reply at once; their work runs after.

    Body ``{"owner": [{key, ref, kind, answer, text?, attachments?}],
    "chief": {key, head, owner_heading, owner_lines: [{key, line}], also,
    plan_updated_at?, answered_ids?} | null}``. ``answer`` is ``validated`` /
    ``problem`` for a validate-after item and ``done`` / ``pending`` /
    ``pause`` / ``close`` for a before-start one; a problem carries its
    ``text``. A malformed answer, a bad key or more than the cap fails the
    whole request (400) before anything is stored.

    The reply is one job per answer (:mod:`src.board.cards.answer_jobs`), owner
    checks first, in the order given. A background task then applies them in
    that order and tells the chief last, so the message names only the owner
    checks that landed. A key already on file is not run again.

    The chief questions the message answers are marked answered now; one
    already answered, or no longer waiting, is taken out of the message and
    reported in ``already`` (``{key, reason, answer}``).
    """
    body = await maybe_json(request)
    jobs = _validated_jobs(body)
    cfg: WebappConfig = request.app.state.webapp_config
    already = await run_on(BOARD_FILES, _claim_questions, cfg, jobs)
    stored = await run_on(BOARD_FILES, answer_jobs.accept, jobs)
    fresh = [j["key"] for j in stored if j["state"] == answer_jobs.RECEIVED]
    kinds = Counter(
        j["payload"]["answer"]["answer"] for j in jobs if j["kind"] == answer_jobs.OWNER_CHECK
    )
    logger.info(
        "ℹ️ Board answers received: %d owner checks (%s), chief message %s; %d new",
        sum(kinds.values()), ", ".join(f"{k} {n}" for k, n in sorted(kinds.items())) or "none",
        "yes" if any(j["kind"] == answer_jobs.CHIEF_SEND for j in jobs) else "no", len(fresh),
    )
    _run_in_background(request.app, fresh)
    return {"jobs": [answer_jobs.public(j) for j in stored], "already": already}


@router.post("/api/board/answers/{key}/retry")
async def post_answer_retry(key: str, request: Request) -> Dict[str, Any]:
    """Run a failed answer again; any other answer comes back as it is (404 unknown).

    Only a ``failed`` job runs again, so a Retry of one that landed, or may
    have, never posts a second comment or sends a second message.
    """
    job = await run_on(BOARD_FILES, answer_jobs.retry, key)
    if job is None:
        raise HTTPException(status_code=404, detail="no such answer")
    if job["state"] == answer_jobs.RECEIVED:
        logger.info("ℹ️ Board answer %s (%s) retried", job["label"], key[:8])
        _run_in_background(request.app, [key])
    return {"job": answer_jobs.public(job)}


@router.post("/api/board/answers/{key}/dismiss")
async def post_answer_dismiss(key: str) -> Dict[str, Any]:
    """Drop the row of a chief message that never showed up (404 unknown, 409 not yet)."""
    job = await run_on(BOARD_FILES, answer_jobs.dismiss, key)
    if job is None:
        raise HTTPException(status_code=404, detail="no such answer")
    if not (job["state"] == answer_jobs.UNCONFIRMED and job.get("dismissible")):
        raise HTTPException(status_code=409, detail="that answer cannot be dismissed")
    # No sign the chief got it, so its questions can be answered again.
    await run_on(BOARD_FILES, chief_answers.release, key)
    logger.info("ℹ️ Board answer %s (%s) dismissed unconfirmed", job["label"], key[:8])
    return {"dismissed": True, "key": key}


def _validated_jobs(body: Dict[str, Any]) -> List[Dict[str, Any]]:
    """The jobs an answers body asks for, or 400 with what is wrong."""
    raw = body.get("owner") or []
    chief = body.get("chief")
    if not isinstance(raw, list) or len(raw) > _MAX_ANSWERS:
        count = len(raw) if isinstance(raw, list) else "no"
        logger.warning("⚠️ Board answers refused: %s owner answers, the cap is %d", count, _MAX_ANSWERS)
        raise HTTPException(status_code=400, detail=f"owner must be a list of at most {_MAX_ANSWERS}")
    if not raw and not chief:
        raise HTTPException(status_code=400, detail="no answers to send")
    try:
        jobs = [_owner_job(a) for a in raw]
        if chief:
            jobs.append(_chief_job(chief))
    except ValueError as exc:
        logger.warning("⚠️ Board answers refused (%d owner answers): %s", len(raw), exc)
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    keys = [j["key"] for j in jobs]
    if len(set(keys)) != len(keys):
        raise HTTPException(status_code=400, detail="each answer needs its own key")
    return jobs


def _owner_job(raw: Any) -> Dict[str, Any]:
    if not isinstance(raw, dict):
        raise ValueError("an answer must be an object")
    key = answer_jobs.valid_key(raw.get("key"))
    ans = owner_checks.validate_answer(raw)
    return {"key": key, "kind": answer_jobs.OWNER_CHECK, "label": ans["ref"], "payload": {"answer": ans}}


def _text(raw: Dict[str, Any], name: str) -> str:
    value = raw.get(name) or ""
    if not isinstance(value, str) or len(value) > _MAX_CHIEF_TEXT:
        raise ValueError(f"chief {name} must be text of at most {_MAX_CHIEF_TEXT} characters")
    return value


def _chief_job(raw: Any) -> Dict[str, Any]:
    if not isinstance(raw, dict):
        raise ValueError("the chief message must be an object")
    key = answer_jobs.valid_key(raw.get("key"))
    lines = raw.get("owner_lines") or []
    if not isinstance(lines, list) or len(lines) > _MAX_ANSWERS:
        raise ValueError(f"owner_lines must be a list of at most {_MAX_ANSWERS}")
    owner_lines = []
    for line in lines:
        if not isinstance(line, dict) or not isinstance(line.get("line"), str):
            raise ValueError("an owner line must be {key, line}")
        owner_lines.append({"key": answer_jobs.valid_key(line.get("key")), "line": line["line"]})
    ids: Any = raw.get("answered_ids")
    if ids is not None:
        ids = chief_answers.clean_ids(ids)
        if ids is None:
            raise ValueError("answered_ids must be a list of strings")
    payload = {
        "head": _text(raw, "head"), "owner_heading": _text(raw, "owner_heading"),
        "owner_lines": owner_lines, "also": _text(raw, "also").strip(),
        "plan_updated_at": _text(raw, "plan_updated_at"), "answered_ids": ids or [],
    }
    if not payload["head"] and not owner_lines and not payload["also"]:
        raise ValueError("the chief message is empty")
    return {"key": key, "kind": answer_jobs.CHIEF_SEND, "label": "chief", "payload": payload}


def _claim(
    cfg: WebappConfig, key: str, payload: Dict[str, Any], *, refuse_gone: bool
) -> List[Dict[str, str]]:
    """Mark the chief questions job ``key`` answers, cutting from ``payload``
    those it must not send; the refused ones."""
    plan = chief_answers.read_plan_with_answers(Path(cfg.chief_plan_file), cfg.github_owner)
    try:
        payload["head"], refused = chief_answers.claim(
            plan, payload["head"], payload["answered_ids"], key, refuse_gone=refuse_gone,
        )
    except OSError as exc:
        logger.warning("⚠️ chief answered marks not written: %s", exc)
        return []
    return refused


def _claim_questions(cfg: WebappConfig, jobs: List[Dict[str, Any]]) -> List[Dict[str, str]]:
    """Claim the chief message's questions before it is stored; drop the
    message from ``jobs`` when nothing in it is left to say."""
    job = next((j for j in jobs if j["kind"] == answer_jobs.CHIEF_SEND), None)
    # A key on file is a resubmit: it was claimed when first received.
    if job is None or answer_jobs.get(job["key"]) is not None:
        return []
    payload = job["payload"]
    refused = _claim(cfg, job["key"], payload, refuse_gone=True)
    if refused and not (payload["head"] or payload["owner_lines"] or payload["also"]):
        jobs.remove(job)
    return refused


# ------------------------------------------------------------ the worker

# A task with no reference left can be collected mid-run.
_TASKS: Set["asyncio.Task[None]"] = set()
# Owner-check keys a chief message waits on, set when that job finishes.
_SETTLED: Dict[str, asyncio.Event] = {}


def _run_in_background(app: Any, keys: List[str]) -> None:
    """Run ``keys``' jobs, in order, after the request has answered."""
    if not keys:
        return
    task = asyncio.get_running_loop().create_task(_run_jobs(app, keys))
    _TASKS.add(task)
    task.add_done_callback(_TASKS.discard)


async def resume_answer_jobs(app: Any) -> None:
    """At start: run the answers a restart left waiting (the lifespan calls it)."""
    keys = await run_on(BOARD_FILES, answer_jobs.recover)
    if keys:
        logger.info("ℹ️ resuming %d Board answer(s) left waiting by a restart", len(keys))
        await _run_jobs(app, keys)


async def _run_jobs(app: Any, keys: List[str]) -> None:
    for key in keys:
        try:
            await _run_job(app, key)
        except Exception as exc:  # noqa: BLE001 — one answer's crash must not strand the rest
            logger.exception("❌ Board answer %s crashed", key[:8])
            await _finish(key, answer_jobs.FAILED, reason=f"unexpected error: {exc}")


async def _finish(key: str, state: str, *, reason: str = "", detail: str = "") -> None:
    """Record job ``key``'s final state and wake a chief message waiting on it."""
    await run_on(BOARD_FILES, answer_jobs.update, key, state, reason=reason, detail=detail)
    if state == answer_jobs.FAILED:
        await run_on(BOARD_FILES, chief_answers.release, key)
    settled = _SETTLED.get(key)
    if settled is not None:
        settled.set()


# What a running row says it is doing, per kind.
_RUNNING_DETAIL = {answer_jobs.OWNER_CHECK: "posting to GitHub", answer_jobs.CHIEF_SEND: "telling the chief"}


async def _run_job(app: Any, key: str) -> None:
    queued = await run_on(BOARD_FILES, answer_jobs.get, key)
    if queued is None:
        return
    job = await run_on(BOARD_FILES, answer_jobs.claim, key, _RUNNING_DETAIL[queued["kind"]])
    if job is None:
        return
    cfg: WebappConfig = app.state.webapp_config
    if job["kind"] == answer_jobs.OWNER_CHECK:
        result = await run_on(OUTBOUND, _apply, cfg, job["payload"]["answer"])
        state, reason, detail = (
            (answer_jobs.DONE, "", "saved") if result["ok"] else (answer_jobs.FAILED, result["error"], "")
        )
    else:
        state, reason, detail = await _tell_chief(cfg, key, job["payload"])
    await _finish(key, state, reason=reason, detail=detail)
    logger.info("ℹ️ Board answer %s (%s): %s%s", job["label"], key[:8], state, f": {reason}" if reason else "")


def _chief_message(payload: Dict[str, Any]) -> str:
    """The one message for the chief: the sheet's head, the owner checks that
    landed under their heading, then ``Also:``; ``""`` when there is nothing."""
    parts = [payload["head"]] if payload["head"] else []
    landed = []
    for line in payload["owner_lines"]:
        job = answer_jobs.get(line["key"])
        if job is not None and job["state"] == answer_jobs.DONE:
            landed.append(line["line"])
    if landed:
        parts.append(payload["owner_heading"])
        parts.extend(landed)
    if payload["also"]:
        parts.append("Also: " + payload["also"])
    return "\n".join(parts)


async def _await_owner_jobs(keys: List[str]) -> None:
    """Return once none of ``keys`` is received or running, or after the wait cap.

    Each waited key gets an event its job's task sets when it finishes
    (:func:`_run_job`); a job that finished before its event existed is caught
    by the second read, so no finish is missed and nothing polls.
    """
    waiting = (answer_jobs.RECEIVED, answer_jobs.RUNNING)

    async def unfinished(among: List[str]) -> List[str]:
        jobs = {j["key"]: j["state"] for j in await run_on(BOARD_FILES, answer_jobs.snapshot)}
        return [k for k in among if jobs.get(k) in waiting]

    pending = await unfinished(keys)
    if not pending:
        return
    events = {k: _SETTLED.setdefault(k, asyncio.Event()) for k in pending}
    try:
        finished = set(pending) - set(await unfinished(pending))
        for k in finished:
            events[k].set()
        await asyncio.wait_for(asyncio.gather(*(e.wait() for e in events.values())), _OWNER_WAIT_S)
    except asyncio.TimeoutError:
        logger.warning("⚠️ chief message sent before all its owner checks finished: %s", ", ".join(pending))
    finally:
        for k in pending:
            _SETTLED.pop(k, None)


def _chief_history(
    live: List[Dict[str, Any]], rows: Dict[str, Any]
) -> Tuple[Optional[Path], str]:
    """The running chief's transcript and its flavor; ``None`` when unknown.

    Never raises: not knowing where to look must not stop a send.
    """
    chief = chief_identity.find_chief(live)
    if not chief:
        return None, "claude"
    try:
        path, flavor, _why = history_path(chief, rows, live)
    except OSError as exc:
        logger.warning("⚠️ chief chat not located: %s", exc.__class__.__name__)
        return None, "claude"
    return path, flavor or "claude"


def recheck_chief_sends(
    live: List[Dict[str, Any]], rows: Dict[str, Any], jobs: List[Dict[str, Any]]
) -> List[Dict[str, Any]]:
    """The Board read's jobs, after looking for any unconfirmed chief message.

    Reads nothing when none is waiting. A check that fails leaves the jobs as
    they were: unconfirmed, never done.
    """
    if not chief_receipt.waiting(jobs):
        return jobs
    try:
        chief_receipt.recheck(*_chief_history(live, rows))
    except Exception:  # noqa: BLE001 — the Board still loads without the check
        logger.exception("❌ checking unconfirmed chief messages failed")
        return jobs
    return answer_jobs.snapshot()


async def _tell_chief(cfg: WebappConfig, key: str, payload: Dict[str, Any]) -> Tuple[str, str, str]:
    """Type the message into the running chief; ``(state, reason, detail)``.

    Done only when the chief's terminal confirmed the submit; a message typed
    but not confirmed is ``unconfirmed``, never sent again, and done only once
    :mod:`src.board.chief_receipt` finds it in the chief's chat.
    """
    await _await_owner_jobs([line["key"] for line in payload["owner_lines"]])
    # A Retry gave its questions back; another send may have taken one since.
    await run_on(BOARD_FILES, _claim, cfg, key, payload, refuse_gone=False)
    text = await run_on(BOARD_FILES, _chief_message, payload)
    if not text:
        return answer_jobs.DONE, "", "nothing to tell the chief: no owner check landed"
    live, state, host_error = await _live_sessions_with_chief_label(cfg)
    if host_error:
        return answer_jobs.FAILED, "the session host is unreachable, so the chief was not told", ""
    chief = chief_identity.find_chief(live)
    if not chief:
        return answer_jobs.FAILED, "the chief is not running: start it, then Retry", ""
    sid = str(chief.get("session_id") or "")
    path, flavor = await run_on(SESSION_FILES, _chief_history, live, state.get("rows") or {})
    await run_on(BOARD_FILES, chief_receipt.note_sending, key, text, path, flavor)
    try:
        verdict = await run_on(
            SESSION_HOST, session_client.send_input, cfg.session_host_port, sid, text, True,
        )
    except session_client.SessionHostError as exc:
        await audit_off_loop(audit.session_log, sid, "input", bytes=len(text), submit=True,
                             reason="error", detail=str(exc)[:200])
        return answer_jobs.FAILED, f"the chief was not told: {exc}", ""
    verdict = verdict if isinstance(verdict, dict) else {}
    await audit_off_loop(
        audit.session_log, sid, "input", bytes=len(text), submit=True,
        reason=verdict.get("reason"), submit_confirmed=verdict.get("submit_confirmed"),
        preview=text[:120] or None,
    )
    submit_state = verdict.get("submit_state")
    if submit_state == "confirmed":
        return answer_jobs.DONE, "", "chief told"
    # state-literal-exempt: the session-host's own submit verdict, read here and never stored
    if submit_state == "pending":
        return (answer_jobs.UNCONFIRMED,
                "typed into the chief; Enter waits for its turn to end: check the chief", "")
    why = verdict.get("reason") or "no verdict"
    return (answer_jobs.UNCONFIRMED,
            f"typed into the chief, but its terminal did not confirm it ({why})", "")


@router.post("/api/board/ci/dismiss")
async def post_ci_dismiss(request: Request) -> Dict[str, Any]:
    """Mark a red CI run as dealt with, so its card leaves the Board.

    Body: ``{"repo": str, "workflow": str, "run_id": int}``. Only the red run a
    card shows now is dismissible; any other (a run since replaced, a green
    workflow, an unreadable repo) answers 409. The workflow's next red run
    raises a fresh card.
    """
    body = await maybe_json(request)
    repo, workflow, run_id = body.get("repo"), body.get("workflow"), body.get("run_id")
    if (
        not isinstance(repo, str) or not isinstance(workflow, str)
        or not isinstance(run_id, int) or isinstance(run_id, bool)
    ):
        raise HTTPException(
            status_code=400, detail="repo and workflow must be strings and run_id an integer"
        )
    if not ci_runs.is_red_run(ci_runs.snapshot(), repo, workflow, run_id):
        raise HTTPException(status_code=409, detail="that run is not a current red CI run")
    try:
        await run_on(BOARD_FILES, ci_dismissed.dismiss, repo, workflow, run_id)
    except OSError as exc:
        logger.warning("⚠️ CI alert dismissal not written: %s", exc)
        raise HTTPException(status_code=500, detail="dismissal not written")
    return {"dismissed": True, "repo": repo, "workflow": workflow, "run_id": run_id}


@router.post("/api/board/proof/{repo}/{pr}/accept")
async def accept_proof_doubt(repo: str, pr: int) -> Dict[str, Any]:
    """The owner's "Looks fine" on the proof judge's doubt: remembered, and the row stops asking.

    404 when there is no doubt on file for that PR (no verdict, or an ``ok`` or
    ``not_judged`` one), so a stale tap changes nothing.
    """
    try:
        row = await run_on(BOARD_FILES, proof_verdicts.accept, repo, pr)
    except OSError as exc:
        logger.warning("⚠️ proof verdict %s#%s not saved: %s", repo, pr, exc)
        raise HTTPException(status_code=500, detail="the owner's call could not be saved")
    if row is None:
        raise HTTPException(status_code=404, detail="no judged doubt for that PR")
    return {"repo": repo, "pr": pr, "verdict": proof_verdicts.public(row)}


@router.post("/api/board/proof/{repo}/{pr}/judge")
async def judge_proof(request: Request, repo: str, pr: int) -> Dict[str, Any]:
    """Judge one PR's stored proof now and store the verdict (loopback only).

    Body ``{"issue": N}``. A lane calls it before merge so a doubt blocks the
    merge; the reply's ``state`` is ``ok``, ``doubt`` (its ``verdict`` lists
    ``doubts``) or ``not_judged`` (its ``verdict`` says the ``reason``). The
    judge runs on its own thread and may take minutes.
    """
    client_host = request.client.host if request.client else ""
    if not is_pc_itself(client_host, request.headers):
        logger.info("ℹ️ proof judge %s#%s refused: not loopback", repo, pr)
        raise HTTPException(status_code=403, detail="the judge route takes calls from this PC only")
    body = await maybe_json(request)
    issue = body.get("issue")
    if not isinstance(issue, int) or isinstance(issue, bool) or issue <= 0 or pr <= 0:
        raise HTTPException(status_code=400, detail="issue and pr must be positive integers")
    cfg: WebappConfig = request.app.state.webapp_config
    try:
        row = await proof_judge.judge_on_demand(cfg, repo, issue, pr)
    except OSError as exc:
        logger.warning("⚠️ proof verdict %s#%s not saved: %s", repo, pr, exc)
        raise HTTPException(status_code=500, detail="the verdict could not be saved")
    return {"repo": repo, "pr": pr, "state": row.get("state"), "verdict": proof_verdicts.public(row)}

# A fix filed from a Done row follows the fleet's issue-title style and type label.
FIX_TITLE_MAX = 72
FIX_LABELS = ("bug",)


def proof_source(raw: Any, delegate: bool) -> Optional[Dict[str, int]]:
    """``{"pr", "issue"}`` of the Done row a File a fix answers, or ``None`` for a plain filing.

    With one, ``POST /api/board/issues/file`` holds the title to
    :data:`FIX_TITLE_MAX` and labels the issue :data:`FIX_LABELS`. The
    delegate token may file but never answer a Done row.
    """
    if raw is None:
        return None
    if delegate:
        raise HTTPException(status_code=403, detail="the delegate token cannot answer a Done row")
    if not isinstance(raw, dict) or not all(
        isinstance(raw.get(k), int) and not isinstance(raw.get(k), bool) for k in ("pr", "issue")
    ):
        raise HTTPException(status_code=400, detail="proof must carry integer pr and issue")
    return {"pr": raw["pr"], "issue": raw["issue"]}


def answer_doubt_with_fix(cfg: WebappConfig, repo: str, proof: Dict[str, int],
                          url: str, title: str) -> Dict[str, Any]:
    """After File a fix filed ``url``: mark the doubt answered and tell the chief.

    Runs off the loop, once the issue exists. ``recorded`` false means the row
    still asks (no doubt on file, the URL named no issue, or the write
    failed); ``chief`` is :mod:`src.chief.events.fix_filed`'s outcome, ``unknown``
    when there was no issue number to name.
    """
    number = github_client.issue_number_from_url(url)
    if number is None:
        logger.warning("⚠️ filed fix %s names no issue number: the doubt stays open", url)
        return {"number": None, "recorded": False, "chief": "unknown"}
    ref = f"{repo}#{number}"
    try:
        recorded = proof_verdicts.record_filed(repo, proof["pr"], ref, url) is not None
    except OSError as exc:
        logger.warning("⚠️ filed fix %s not recorded on %s#%s: %s", ref, repo, proof["pr"], exc)
        recorded = False
    source = {"repo": repo, "issue": proof["issue"], "pr": proof["pr"]}
    chief = fix_filed.publish_fix_filed(Path(cfg.chief_inbox_dir), repo, number, url, title, source)
    return {"number": number, "recorded": recorded, "chief": chief}


@router.post("/api/board/digest/read")
async def post_digest_read() -> Dict[str, Any]:
    """The morning digest was read: Dismiss, or the answer sheet submitted.

    Token-gated: it only hides a card until the next morning, on every device.
    """
    try:
        at = await run_on(BOARD_FILES, morning_digest.record_read)
    except OSError as exc:
        logger.warning("⚠️ Board digest read stamp not written: %s", exc)
        raise HTTPException(status_code=500, detail="digest not marked read")
    return {"read_at": at}

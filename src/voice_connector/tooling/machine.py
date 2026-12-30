"""This machine by voice: the hub's process list, resource report and flagged
processes, and its guarded actions.

An action is the hub's dry run, held for read-back with everything the hub says
goes down with it, and then its single-use confirm, sent once by
``confirm_action``. Nothing here reads as success unless the hub answered
``confirmed``, and nothing unread reads as fine.
"""

from __future__ import annotations

import logging
import threading
from typing import Any, Callable, Dict, List, Mapping, Optional

from src.clients import hub_machine
from src.clients.hub_machine import (
    HubError,
    HubMachine,
    HubOutcomeUnknown,
    HubRefused,
    HubUnreachable,
)
from src.voice_connector.answers import VoiceToolError, clip
from src.voice_connector.standing.config import CALL_BUDGET_S

logger = logging.getLogger(__name__)

TOOL = "machine_action"
# What each action needs named; the rest take nothing.
ACTIONS: Dict[str, Optional[str]] = {
    "stop-process": "pid",
    "wsl-terminate": "distro",
    "wsl-shutdown": None,
    "docker-restart": None,
    "container-restart": "container",
    "docker-prune": None,
}
PAGE_SIZE = 15
SORTS = {"memory": "memory_mb", "cpu": "cpu_percent"}
_OFFENDERS = 3
# Under the call budget, so a slow action is answered before the voice app gives up.
RUN_ANSWER_S = CALL_BUDGET_S - 3.0
_SPENT = ("confirm-unknown", "confirm-expired")

OutcomeSink = Callable[[Dict[str, Any]], None]


def _asked(call: Callable[[], Dict[str, Any]], nothing: str) -> Dict[str, Any]:
    """One hub call that changes nothing, its failures as spoken errors."""
    try:
        return call()
    except HubUnreachable as exc:
        logger.info(f"ℹ️ voice connector: the hub is not reachable: {exc}")
        raise VoiceToolError(f"The hub is not reachable right now, so {nothing}.") from exc
    except HubRefused as exc:
        raise VoiceToolError(f"The hub refused: {_plain(exc)}. So {nothing}.") from exc
    except HubError as exc:
        logger.warning(f"⚠️ voice connector: no usable answer from the hub: {exc}")
        raise VoiceToolError(f"The hub gave no usable answer, so {nothing}.") from exc


def _plain(exc: HubRefused) -> str:
    return clip(str(exc), 300).removeprefix("Refused: ").rstrip(".")


# ------------------------------------------------------------------ reads

def _process(row: Mapping[str, Any]) -> Dict[str, Any]:
    owner = row.get("owner") if isinstance(row.get("owner"), dict) else {}
    out = {"pid": row.get("pid"), "name": row.get("name"), "entry": row.get("entry"),
           "memory_mb": row.get("memory_mb"), "cpu_percent": row.get("cpu_percent"),
           "owner": owner.get("class") or "unknown"}
    # A counter the hub could not read is said as unknown, never dropped or zero.
    for key in ("memory_mb", "cpu_percent"):
        if out[key] is None:
            out[key] = "unknown"
    if not out["entry"]:
        del out["entry"]
    return out


def _listing(hub: HubMachine, nothing: str) -> List[Dict[str, Any]]:
    body = _asked(lambda: hub.read(hub_machine.PROCESSES), nothing)
    rows = body.get("processes")
    if not isinstance(rows, list):
        raise VoiceToolError(f"The process list is unknown: {clip(body.get('reason'), 200) or 'the hub did not read it'}. "
                             f"So {nothing}.")
    return [r for r in rows if isinstance(r, dict)]


def processes(hub: HubMachine, query: Optional[str] = None, sort: str = "memory", page: int = 1) -> Dict[str, Any]:
    """One page of the process list, biggest first by memory or CPU."""
    key = SORTS.get(str(sort or "memory").strip().lower())
    if key is None:
        raise VoiceToolError("Sort by memory or by cpu.")
    rows = _listing(hub, "nothing was read")
    words = (query or "").lower().split()
    if words:
        rows = [r for r in rows if all(w in f"{r.get('name')} {r.get('entry') or ''} {r.get('pid')}".lower()
                                       for w in words)]
    rows.sort(key=lambda r: r.get(key) if isinstance(r.get(key), (int, float)) else -1.0, reverse=True)
    pages = max(1, -(-len(rows) // PAGE_SIZE))
    page = min(max(1, int(page or 1)), pages)
    message = (f"{len(rows)} process{'es' if len(rows) != 1 else ''}, by {str(sort).lower()}, page {page} of {pages}."
               if rows else "No process matches that.")
    return {"processes": [_process(r) for r in rows[(page - 1) * PAGE_SIZE: page * PAGE_SIZE]],
            "page": page, "pages": pages, "total": len(rows), "message": message}


def flags(hub: HubMachine, page: int = 1) -> Dict[str, Any]:
    """One page of the flagged processes. A check that could not be made is never
    "nothing found"."""
    body = _asked(lambda: hub.read(hub_machine.FLAGS), "nothing was read")
    found = body.get("flagged")
    reason = clip(body.get("reason"), 300)
    if not isinstance(found, list):
        return {"state": "unknown", "flagged": None,
                "message": f"Which processes are stuck is unknown: {reason or 'the hub did not read it'}."}
    out = []
    for row in found:
        if not isinstance(row, dict):
            continue
        entry = {**_process(row), "why": [f.get("reason") for f in row.get("flags") or [] if isinstance(f, dict)]}
        entry.pop("cpu_percent", None)
        if row.get("report_only"):
            entry["report_only"] = True
        out.append(entry)
    checks = body.get("checks") if isinstance(body.get("checks"), dict) else {}
    unmade = [name.replace("_", " ") for name, c in checks.items()
              if not isinstance(c, dict) or c.get("state") != "ok"]
    state = "ok" if body.get("state") == "ok" else "unknown"
    total = len(out)
    pages = max(1, -(-total // PAGE_SIZE))
    page = min(max(1, int(page or 1)), pages)
    message = (f"{total} flagged process{'es' if total != 1 else ''}, page {page} of {pages}."
               if total else "No process is flagged.")
    if state != "ok" or unmade:
        missing = ", ".join(unmade) or reason or "some checks"
        message += f" Not all checks could be made ({missing}), so this is not an all clear."
    return {"state": state, "flagged": out[(page - 1) * PAGE_SIZE: page * PAGE_SIZE], "page": page,
            "pages": pages, "total": total, "message": message}


def _spoken_section(name: str, section: Any) -> str:
    if not isinstance(section, dict) or section.get("state") != "ok":
        state = section.get("state") if isinstance(section, dict) else None
        return f"{name} is {state or 'unknown'}"
    return ""


def report(hub: HubMachine) -> Dict[str, Any]:
    """RAM, CPU, commit, kernel pools, drives and the top offenders."""
    body = _asked(lambda: hub.read(hub_machine.REPORT), "nothing was read")
    keys = ("host_id", "verdict", "reason", "sampled_at", "ram", "cpu", "commit", "kernel_pools", "drives")
    out: Dict[str, Any] = {key: body.get(key) for key in keys}
    out["verdict"] = out["verdict"] or "unknown"
    offenders = body.get("offenders") if isinstance(body.get("offenders"), dict) else {}
    by_metric = offenders.get("by_metric")
    out["offenders"] = ({k: v[:_OFFENDERS] for k, v in by_metric.items() if isinstance(v, list)}
                        if offenders.get("state") == "ok" and isinstance(by_metric, dict) else "unknown")
    unread = [s for s in (_spoken_section(name, body.get(key)) for name, key in (
        ("RAM", "ram"), ("CPU", "cpu"), ("commit", "commit"), ("kernel pools", "kernel_pools"),
        ("drive space", "drives"))) if s]
    if out["offenders"] == "unknown":
        unread.append("the top processes are unknown")
    message = f"The hub's verdict is {out['verdict']}."
    if out.get("reason"):
        message += f" {clip(out['reason'], 240).rstrip('.')}."
    if unread:
        message += f" Not read: {'; '.join(unread)}."
    out["message"] = message
    return out


# ------------------------------------------------------------------ actions

def _target(hub: HubMachine, action: str, given: Mapping[str, Any]) -> Dict[str, Any]:
    needs = ACTIONS[action]
    if needs is None:
        return {}
    value = given.get(needs)
    if needs == "pid":
        if not isinstance(value, int) or isinstance(value, bool):
            raise VoiceToolError("Say which process, by its pid from machine_flags. Nothing was done.")
        row = next((r for r in _listing(hub, "nothing was done") if r.get("pid") == value), None)
        if row is None:
            raise VoiceToolError(f"No process with pid {value} is running. Nothing was done.")
        # The start time pins the process the owner hears named: the hub refuses a reused pid.
        return {"pid": value, "started_at": row.get("started_at")}
    name = str(value or "").strip()
    if not name:
        raise VoiceToolError(f"Say which {needs}. Nothing was done.")
    return {needs: name}


def hold(hub: HubMachine, action: str, **given: Any) -> Dict[str, Any]:
    """The hub's dry run, as the arguments to hold and the words to read back."""
    wanted = str(action or "").strip().lower()
    if wanted not in ACTIONS:
        raise VoiceToolError(f"There is no such action. The actions are {', '.join(ACTIONS)}. Nothing was done.")
    target = _target(hub, wanted, given)
    plan = _asked(lambda: hub.dry_run(wanted, target), "nothing was done")
    down, confirm = plan.get("takes_down"), plan.get("confirm")
    if not isinstance(down, list) or not down or not isinstance(confirm, str) or not confirm:
        raise VoiceToolError("The hub's dry run did not say what goes down, so nothing was held or done.")
    named = "; ".join(str(item) for item in down)
    summary = f"{wanted} on {plan.get('host_id') or 'this machine'} takes down: {named}."
    notes = [str(n).rstrip(".") for n in plan.get("notes") or []]
    if notes:
        summary += f" Also: {'. '.join(notes)}."
    return {"arguments": {"action": wanted, "target": plan.get("target") or target, "confirm": confirm},
            "summary": summary}


def _answer(action: str, verdict: str, message: str, outcome: str) -> Dict[str, Any]:
    return {"machine_action": action, "outcome": outcome, "verdict": verdict, "message": message,
            "action": f"machine:{action}"}


def _run(hub: HubMachine, held: Mapping[str, Any]) -> Dict[str, Any]:
    """Send the confirmed action once and say what the hub's re-read found."""
    action = held["action"]
    try:
        body = hub.run(action, held["target"], held["confirm"])
    except HubUnreachable as exc:
        logger.info(f"ℹ️ voice connector: {action} not sent, the hub is not reachable: {exc}")
        return _answer(action, "unreachable", "The hub is not reachable right now, so nothing was done.", "not sent")
    except HubRefused as exc:
        if exc.kind in _SPENT:
            return _answer(action, f"refused:{exc.kind}", "The hub's confirm had expired or was already used, so "
                           "nothing was done. It was not sent again; a new request is needed.", "refused")
        # A server error that names no refusal says nothing about what was done.
        if exc.status < 500 or exc.kind:
            return _answer(action, f"refused:{exc.kind or exc.status}",
                           f"The hub refused it, so nothing was done: {_plain(exc)}.", "refused")
        return _unknown(action, exc)
    except HubOutcomeUnknown as exc:
        return _unknown(action, exc)
    outcome, detail = body.get("outcome"), clip(body.get("detail"), 300).rstrip(".")
    said = f": {detail}." if detail else "."
    if outcome == "confirmed":
        return _answer(action, "ok", f"Done and confirmed{said}", outcome)
    if outcome == "failed":
        return _answer(action, "failed", f"It failed{said}", outcome)
    return _answer(action, "unconfirmed", f"Not confirmed{said} Do not run it again on your own.", "not confirmed")


def _unknown(action: str, exc: Exception) -> Dict[str, Any]:
    logger.warning(f"⚠️ voice connector: {action} went out with no usable answer: {exc}")
    return _answer(action, "unconfirmed", "Not confirmed: the hub got no usable answer back, so it may or may not "
                   "have happened. It was not sent again.", "not confirmed")


def send_held(hub: HubMachine, held: Mapping[str, Any], late: OutcomeSink,
              answer_s: float = RUN_ANSWER_S) -> Dict[str, Any]:
    """:func:`_run`, answered within ``answer_s``. An action still running then
    is said as not confirmed and carries on; its end goes to ``late``."""
    lock = threading.Lock()
    box: Dict[str, Any] = {}

    def work() -> None:
        try:
            result = _run(hub, held)
        except Exception as exc:  # noqa: BLE001 - a thread's failure must still be an answer
            logger.exception(f"❌ voice connector: {held['action']} broke off")
            result = _unknown(held["action"], exc)
        with lock:
            box["result"] = result
            overdue = box.get("answered", False)
        if overdue:
            late(dict(result))

    thread = threading.Thread(target=work, name="voice-machine-action", daemon=True)
    thread.start()
    thread.join(answer_s)
    with lock:
        if "result" in box:
            return box["result"]
        box["answered"] = True
    return _answer(held["action"], "unconfirmed", "Still running, so not confirmed yet. It was sent once; do not "
                   "run it again on your own.", "not confirmed")

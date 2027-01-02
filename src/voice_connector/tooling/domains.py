"""The bodies of the per-domain tools, ``<domain>_list_actions`` and
``<domain>_run_action``, over a :class:`~.app_capabilities.DomainSource`.

Capabilities are data, not tools: the tool list is fixed when the connector
starts, and an app adding an action changes no tool. Listing pages at
:data:`PAGE_SIZE`. A read runs at once; a write is checked here, then held for
read-back by the caller and sent by ``confirm_action`` through
:func:`send_held`, with the method and path frozen at hold time.
"""

from __future__ import annotations

import json
import logging
from typing import Any, Dict, List, Mapping, Optional

import jsonschema

from src.voice_connector.answers import VoiceToolError
from src.voice_connector.tooling.app_capabilities import (
    AppError,
    AppOutcomeUnknown,
    AppUnreachable,
    Capability,
    DomainSource,
    Manifest,
)

logger = logging.getLogger(__name__)

#: Actions per page of ``<domain>_list_actions``.
PAGE_SIZE = 25
#: The tool name suffixes; the domain name comes first.
LIST_SUFFIX = "_list_actions"
RUN_SUFFIX = "_run_action"
# An argument summary longer than this is cut in the spoken read-back.
_ARGS_WORDS_MAX = 160


def list_tool(domain: str) -> str:
    return domain + LIST_SUFFIX


def run_tool(domain: str) -> str:
    return domain + RUN_SUFFIX


def _manifest(source: DomainSource) -> Manifest:
    name = source.domain.name
    try:
        return source.manifest()
    except AppUnreachable as exc:
        logger.info(f"ℹ️ voice connector: {name} not reachable: {exc}")
        raise VoiceToolError(f"{name} is not reachable right now, so nothing was read or done.") from exc
    except AppError as exc:
        logger.warning(f"⚠️ voice connector: {name} manifest refused: {exc.detail}")
        raise VoiceToolError(f"{name} did not give a usable list of actions, so nothing was done.") from exc


def _entry(cap: Capability) -> Dict[str, Any]:
    entry: Dict[str, Any] = {"id": cap.id, "kind": cap.kind, "description": cap.description}
    if cap.args.get("properties"):
        entry["args"] = cap.args
    return entry


def list_actions(source: DomainSource, page: int = 1, query: Optional[str] = None) -> Dict[str, Any]:
    """One page of the domain's actions, optionally only those whose id or
    description holds every word of ``query``."""
    manifest = _manifest(source)
    caps: List[Capability] = list(manifest.capabilities)
    words = (query or "").lower().split()
    if words:
        caps = [c for c in caps if all(w in f"{c.id} {c.description}".lower() for w in words)]
    pages = max(1, -(-len(caps) // PAGE_SIZE))
    page = min(max(1, int(page or 1)), pages)
    shown = caps[(page - 1) * PAGE_SIZE: page * PAGE_SIZE]
    name = source.domain.name
    if not caps:
        message = f"{name} has no action matching that." if words else f"{name} publishes no actions."
    else:
        message = (f"{len(caps)} {name} action{'s' if len(caps) != 1 else ''}"
                   + (f", page {page} of {pages}" if pages > 1 else "") + ".")
    result: Dict[str, Any] = {"domain": name, "page": page, "pages": pages, "total": len(caps),
                              "actions": [_entry(c) for c in shown], "message": message}
    if manifest.truncated:
        result["warning"] = f"{name} publishes more actions than the connector reads; some are not listed."
    return result


def find(source: DomainSource, action: str) -> Capability:
    """The capability ``action`` names, or a spoken refusal."""
    wanted = str(action or "").strip().lower()
    for cap in _manifest(source).capabilities:
        if cap.id == wanted:
            return cap
    name = source.domain.name
    raise VoiceToolError(f"{name} has no action {wanted!r}; {list_tool(name)} names them. Nothing was done.")


def checked_args(cap: Capability, args: Optional[Mapping[str, Any]]) -> Dict[str, Any]:
    """``args`` once they meet the capability's schema, or a spoken refusal."""
    if args is not None and not isinstance(args, Mapping):
        raise VoiceToolError("args must be an object of named values. Nothing was done.")
    given = dict(args or {})
    try:
        jsonschema.validate(given, cap.args, cls=jsonschema.Draft202012Validator)
    except jsonschema.ValidationError as exc:
        raise VoiceToolError(f"Those arguments do not fit {cap.id}: {exc.message}. Nothing was done.") from exc
    return given


def _args_words(args: Mapping[str, Any]) -> str:
    text = ", ".join(f"{k} {json.dumps(v, ensure_ascii=False)}" for k, v in args.items())
    return text if len(text) <= _ARGS_WORDS_MAX else text[:_ARGS_WORDS_MAX - 1] + "…"


def readback(domain: str, cap: Capability, args: Mapping[str, Any]) -> str:
    """What the owner hears before a write runs."""
    summary = f"{domain}: {cap.description.rstrip('.')}."
    if args:
        summary += f" With {_args_words(args)}."
    return summary


def held_arguments(domain: str, cap: Capability, args: Mapping[str, Any]) -> Dict[str, Any]:
    """What ``confirm_action`` sends: the route is frozen here, so a manifest
    that changes before the owner says yes cannot change what runs."""
    return {"domain": domain, "id": cap.id, "method": cap.method, "path": cap.path,
            "description": cap.description, "args": dict(args)}


def _done(domain: str, action: str, description: str, body: Dict[str, Any]) -> Dict[str, Any]:
    return {"domain": domain, "action_id": action, "result": body, "action": f"{domain}:{action}",
            "message": f"Done: {description}"}


def run_read(source: DomainSource, cap: Capability, args: Optional[Mapping[str, Any]]) -> Dict[str, Any]:
    """A read capability, at once."""
    given = checked_args(cap, args)
    name = source.domain.name
    try:
        body = source.call(cap.method, cap.path, given)
    except AppUnreachable as exc:
        raise VoiceToolError(f"{name} is not reachable right now, so nothing was read.") from exc
    except AppError as exc:
        raise VoiceToolError(f"{name} refused {cap.id}: {exc.detail}") from exc
    return {**_done(name, cap.id, cap.description, body), "message": f"{name}: {cap.id}."}


def send_held(sources: Mapping[str, DomainSource], held: Mapping[str, Any]) -> Dict[str, Any]:
    """Send a confirmed write exactly as it was held. An answer that never
    came back is reported as unconfirmed and never resent."""
    name = held["domain"]
    source = sources.get(name)
    if source is None:  # pragma: no cover - a held write names a domain this server registered
        raise VoiceToolError(f"{name} is not switched on any more. Nothing was done.")
    action = held["id"]
    try:
        body = source.call(held["method"], held["path"], held["args"])
    except AppUnreachable as exc:
        logger.info(f"ℹ️ voice connector: {name}:{action} not sent, {name} not reachable: {exc}")
        return {"domain": name, "action_id": action, "verdict": "unreachable", "action": f"{name}:{action}",
                "message": f"{name} is not reachable right now, so nothing was done."}
    except AppOutcomeUnknown as exc:
        logger.warning(f"⚠️ voice connector: {name}:{action} went out with no answer: {exc}")
        return {"domain": name, "action_id": action, "verdict": "unconfirmed", "action": f"{name}:{action}",
                "message": (f"{name} got the request but did not answer, so it may or may not have "
                            "happened. It was not sent again.")}
    except AppError as exc:
        return {"domain": name, "action_id": action, "verdict": f"failed:{exc.status}",
                # security-exempt: the sibling app's own refusal reason, relayed so the owner's assistant can say why
                "action": f"{name}:{action}", "message": f"{name} refused it: {exc.detail}"}
    return _done(name, action, held["description"], body)

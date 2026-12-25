"""Cross-router helpers — no router imports another router; shared utility
lives here instead.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib.parse import urlencode

from fastapi import HTTPException, Request, WebSocket

from app.webapp.route_pools import AUDIT, MISC_FILES, OUTBOUND, SESSION_HOST, run_on
from src import audit, instance_role
from src import jobs as jobs_mod
from src.auth.webauthn_gate import WebAuthnGate
from src.clients.session import SessionHostError
from src.jobs.registry.config import get_by_id, load_jobs
from src.launching.flags import build_claude_flags, default_effort, effective_effort
from src.launching.presets import contexts_for, efforts_for
from src.safe_files.safe_body import limited_body
from src.session_view.conversation.copilot_host import copilot_signed_in_host
from src.session_view.reading.transcript_locate import (
    copilot_match_settled,
    copilot_session_folder,
    copilot_task_id,
)
from src.usage.export import default_db_path as usage_db_path
from src.usage.origin import launch_origin, request_device_class
from src.usage.origin_log import record_session_open
from src.webapp_config import (
    ALWAYS_ON_CLAUDE_FLAGS,
    VALID_CLAUDE_EFFORTS,
    VALID_CLAUDE_MODELS,
    VALID_CLAUDE_PERMISSION_MODES,
    WebappConfig,
    append_auth_token,
)

#: The largest JSON body a page or a session sends: a long prompt or pasted text fits well inside.
MAX_JSON_BYTES = 8 * 1024 * 1024

logger = logging.getLogger(__name__)

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent.parent
STATIC_DIR = Path(__file__).resolve().parent.parent / "static"


def requested_launch_effort(
    body: Dict[str, Any], agent: str, model_value: str
) -> Optional[str]:
    """The body's per-launch ``effort`` (a launch preset's), ``None`` when absent.

    400 when it is not a string, when no per-launch model was sent for it to
    apply to, or when that model does not offer it; the message names the
    allowed values.
    """
    effort = body.get("effort")
    if effort is None or effort == "":
        return None
    if not isinstance(effort, str):
        raise HTTPException(status_code=400, detail="effort must be a string")
    effort = effort.strip().lower()
    offered = efforts_for(agent, model_value)
    if not model_value or effort not in offered:
        allowed = ", ".join(offered) if offered else "none"
        target = f"{agent}:{model_value}" if model_value else f"{agent} (no model sent)"
        raise HTTPException(
            status_code=400,
            detail=f"effort {effort!r} is not offered by {target}; allowed: {allowed}",
        )
    return effort


def requested_launch_context(
    body: Dict[str, Any], agent: str, model_value: str
) -> Optional[str]:
    """The body's per-launch ``context`` tier (a launch preset's), ``None`` when absent.

    400 when it is not a string, when no per-launch model was sent for it to
    apply to, or when that model offers no such tier; the message names the
    allowed tiers.
    """
    context = body.get("context")
    if context is None or context == "":
        return None
    if not isinstance(context, str):
        raise HTTPException(status_code=400, detail="context must be a string")
    context = context.strip().lower()
    offered = contexts_for(agent, model_value)
    if not model_value or context not in offered:
        allowed = ", ".join(offered) if offered else "none"
        target = f"{agent}:{model_value}" if model_value else f"{agent} (no model sent)"
        raise HTTPException(
            status_code=400,
            detail=f"context {context!r} is not offered by {target}; allowed: {allowed}",
        )
    return context


def known_run_dir(job_id: str, run_id: str) -> Optional[Path]:
    """A registered job's existing run dir, else ``None``.

    Shared by every Jobs route that resolves ``{job_id}/{run_id}`` into a
    directory before doing anything else — the kill, dismiss and get-one-run
    routes in ``jobs.py`` and the pin/artifact/live-output routes in
    ``jobs_run_store_routes.py`` all need this job-exists → join
    run dir → ``is_dir`` sequence, so it lives here instead of inline per
    route.
    """
    if get_by_id(load_jobs(), job_id) is None:
        return None
    run_dir = jobs_mod.runs_dir(job_id) / run_id
    return run_dir if run_dir.is_dir() else None


def claude_flags_payload(cfg: WebappConfig) -> Dict[str, Any]:
    """The claude-code flags subtree embedded as ``/api/config``'s ``"claude"`` section.
    """
    return {
        "model": cfg.claude_model,
        # What the selected model launches at, and the two parts it is made of:
        # the owner's overrides and the selected model's catalog default.
        "effort": effective_effort("claude", cfg.claude_model, cfg),
        "model_efforts": cfg.claude_model_efforts,
        "default_effort": default_effort("claude", cfg.claude_model),
        "verbose": cfg.claude_verbose,
        "debug": cfg.claude_debug,
        "permission_mode": cfg.claude_permission_mode,
        "models_available": list(VALID_CLAUDE_MODELS),
        "efforts_available": list(VALID_CLAUDE_EFFORTS),
        "permission_modes_available": list(VALID_CLAUDE_PERMISSION_MODES),
        "always_on_flags": list(ALWAYS_ON_CLAUDE_FLAGS),
        "computed_flags": build_claude_flags(cfg),
    }


async def audit_off_loop(
    write: Callable[..., None], *args: Any, **kwargs: Any
) -> None:
    """Run one ``src.audit`` write off the event loop.

    Every audit entry point does synchronous ``open``/``write``/``close``:
    ``session_log``/``session_input`` on ``webapp/sessions/<sid>.log``,
    ``audit_event`` on the cross-session log through a logging handler. The
    webapp runs a **single** uvicorn worker (``app/webapp/event_loop.py``), so
    a slow write — disk contention, an AV scanner walking that directory —
    freezes every other live session's in-flight WS output: the "terminal
    opens blank and never paints" class this guards against, same as the
    session-host's own handler.

    Every audit call site across every router goes through this one hop off
    the loop, rather than each router threading its own call — a helper
    copied per router would silently drift back toward the on-loop write
    this exists to prevent.

    Deliberately no try/except: ``audit.session_log``/``session_input``
    already swallow their own ``OSError``, and ``audit_event`` going bang is a
    real fault worth surfacing — the failure semantics are exactly what they
    were before the hop off the loop.
    """
    await run_on(AUDIT, write, *args, **kwargs)


async def maybe_json(request: Request) -> Dict[str, Any]:
    if request.headers.get("content-type", "").startswith("application/json"):
        try:
            # A launch reads its body twice, so keep the checked bytes where Starlette looks for them.
            request._body = await limited_body(request, MAX_JSON_BYTES)
            data = json.loads(request._body)
            return data if isinstance(data, dict) else {}
        except HTTPException:  # over the limit: tell the caller
            raise
        except Exception:
            return {}
    return {}


def safe_int(body: Dict[str, Any], key: str, default: int) -> int:
    """Read an ``int``-ish field out of a decoded request body, falling
    back to ``default`` on anything that doesn't coerce.

    Five call sites (``board.py`` x2, ``board_chief.py``, ``apps.py``,
    ``life_os.py`` — all the PTY-launch routes' ``rows``/``cols`` phone
    terminal-size fields) used to do a bare ``int(body.get(key) or
    default)``: a malformed body (e.g. ``{"rows": "abc"}``) raised an
    uncaught ``ValueError`` that FastAPI turned into a bare 500 instead of
    the 400 this is, from any authenticated caller. Mirrors the already-
    guarded shape ``life_os.py``'s own ``_search_limit`` used for its
    ``limit`` query param.
    """
    raw = body.get(key)
    if not raw:
        return default
    try:
        return int(raw)
    except (TypeError, ValueError):
        return default


def cert_present() -> bool:
    return (
        (PROJECT_ROOT / "webapp" / "certificates" / "cert.pem").exists()
        and (PROJECT_ROOT / "webapp" / "certificates" / "key.pem").exists()
    )


# (mtime, hostname-or-None) of the last classified cert.pem — the cert only
# changes on provision/renew, so one parse per change, not per PTY launch.
_TSNET_CACHE: Optional[tuple[float, Optional[str]]] = None


def tsnet_host_from_cert(cert_path: Optional[Path] = None) -> Optional[str]:
    """The .ts.net hostname the active cert is issued for, or None.

    Returns a hostname only for a genuine ``tailscale cert`` leaf — keyed on
    the ISSUER (Let's Encrypt), because a self-signed leaf also carries the
    ts.net name in its SAN and must keep routing mirrors over loopback
    (same discriminator as scripts/gen_tailscale_cert.py).
    """
    global _TSNET_CACHE
    path = cert_path or (PROJECT_ROOT / "webapp" / "certificates" / "cert.pem")
    try:
        mtime = path.stat().st_mtime
    except OSError:
        return None
    if cert_path is None and _TSNET_CACHE is not None and _TSNET_CACHE[0] == mtime:
        return _TSNET_CACHE[1]
    host: Optional[str] = None
    try:
        from cryptography import x509
        from cryptography.x509.oid import NameOID

        cert = x509.load_pem_x509_certificate(path.read_bytes())
        issuer_orgs = [
            attr.value
            for attr in cert.issuer.get_attributes_for_oid(NameOID.ORGANIZATION_NAME)
        ]
        if any("let's encrypt" in str(org).lower() for org in issuer_orgs):
            san = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName)
            for name in san.value.get_values_for_type(x509.DNSName):
                if ".ts.net" in name:
                    host = name
                    break
    except Exception:
        host = None
    if cert_path is None:
        _TSNET_CACHE = (mtime, host)
    return host


def mirror_url(request: Request, cfg: WebappConfig, sid: str) -> str:
    """The URL a launcher-spawned PC terminal window opens for ``sid``.

    Self-signed / no cert → loopback, whose auth bypass the mirror rides.
    With a Tailscale LE cert the loopback URL would hit a
    hostname-mismatch interstitial (the cert names only the ts.net host), so
    the mirror targets the ts.net URL instead and carries its credentials
    explicitly: ``?token=`` bootstraps the bearer (same mechanism as the
    tunnel URL) and ``?tt=`` a server-minted terminal token when the passkey
    gate is configured. Trust-equivalent to the loopback bypass — the window
    is spawned by this server, on this machine, for this user;
    the SPA strips both params from the visible URL on boot.
    """
    ts_host = tsnet_host_from_cert()
    if ts_host is None:
        scheme = "https" if cert_present() else "http"
        return f"{scheme}://127.0.0.1:{cfg.port}/?terminal={sid}"
    url = append_auth_token(
        f"https://{ts_host}:{cfg.port}/?terminal={sid}", cfg.auth_token
    )
    gate = getattr(request.app.state, "webauthn_gate", None)
    if gate is not None and WebAuthnGate.configured(cfg):
        url += "&" + urlencode({"tt": gate.mint_local_token()})
    return url


# ------------------------------------------------- provider session links
#
# Claude Code's remote-control card prints an ``https://claude.ai/code/session_…``
# URL into the PTY. That link is authenticated by the Anthropic account and
# opens from any browser on any network, unlike this launcher's own
# ``?session=`` deep link, which is tailnet-gated by design. Both the Coding
# tab (``/api/claude-code/sessions``) and the Board (``/api/board``) hand it
# to the client as ``web_url``, so the resolution lives here rather than in
# either router (the Coding tab captured it first, the Board shares the field).

_CLAUDE_WEB_URL_RE = re.compile(
    r"https://claude\.ai/code/session_"
    r"\s*([A-Za-z0-9](?:\s*[A-Za-z0-9]){23})(?![A-Za-z0-9])"
)
_ANSI_CSI_RE = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
_SESSION_LINK_SCAN_BYTES = 512 * 1024
# The card's own words, and how far after them its link sits (the OSC-8 target
# comes first; measured under 60 characters).
_CLAUDE_CARD_RE = re.compile(r"/remote-control\s*is\s*active")
_CARD_URL_SPAN = 1024
# Antigravity's Remote Control (``agy --remote-control``) prints "Remote
# control on for this session." then "Open https://antigravity.google.com/r/
# <uuid>-v<n> on another device to take over." The visible link wraps at the
# terminal width, but the OSC-8 hyperlink target around it carries the whole
# URL unbroken at any width, so a strict match is enough.
_AGY_WEB_URL_RE = re.compile(
    r"https://antigravity\.google\.com/r/"
    r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}-v[0-9]+"
    r"(?![0-9A-Za-z])"
)
_AGY_CARD_RE = re.compile(r"Remote control on for this session")
# agy's welcome line when it has no account; Remote Control needs one.
_AGY_SIGNED_OUT = b"You are currently not signed in"
AGY_LINK_NOTE_SIGNED_OUT = "Remote link unavailable: agy is signed out, so Remote Control is off"
AGY_LINK_NOTE_PENDING = (
    "Remote link unavailable: agy has not printed one. Remote Control may be "
    "off in agy's settings or not set up on this machine"
)
# Re-read between chunks so a card cut by a boundary is still seen whole.
_CARD_OVERLAP_BYTES = 4096

# A captured URL never changes for a session id, so memoize the hit: the
# Coding-tab poll and the Board poll both run on a 5s cadence and overlap
# while the Board tab is up (main.js — fetchSessions is not tab-gated), which
# without this would re-scan up to 1 MiB of every live transcript twice every
# five seconds. An empty result means the card has not been printed *yet*, so
# a miss is cached only against the transcript it was read from: its
# size and mtime, from one stat. An unchanged transcript is not reopened on
# the next poll (a long-lived session whose card scrolled out of both windows
# re-read 1 MiB every tick, and each open is another chance at the
# multi-second stall once measured); one that has grown is scanned again.
_PROVIDER_URL_CACHE: Dict[str, str] = {}
_PROVIDER_URL_MISSES: Dict[str, Tuple[int, int]] = {}
# Why an agent that should print a link has not, kept beside the miss so a
# cached miss still answers with its reason.
_PROVIDER_URL_NOTES: Dict[str, str] = {}
_PROVIDER_URL_CACHE_MAX = 512
# A session that prints its card late (a long first replay) pushes it past the
# head window, and later output pushes it out of the tail. When both windows
# miss, the rest of the transcript is searched for the card itself; this holds
# how far each session has been searched, so only new output is read after that.
_PROVIDER_CARD_SCANNED: Dict[str, int] = {}

# GitHub Copilot's enterprise web view addresses a task as
# ``https://<host>/copilot/tasks/<task id>``. The host is the one the
# Copilot CLI itself is signed in to (its own config, read by
# ``copilot_signed_in_host``), so it is never a repo value; the
# ``copilot_web_url_prefix`` setting only overrides it. github.com is not
# derived: that template is the enterprise view, and a github.com account
# gets a link only through the override. The session's folder is cached per
# launcher session, never the URL or the task id: a sign-in or override change
# applies on the next poll, and so does a task id written later. ``None`` is a
# settled miss: the launch window has closed with no single matching folder,
# so the match is never re-run.
_COPILOT_FOLDERS: Dict[str, Optional[Path]] = {}
_COPILOT_TASKS_PATH = "/copilot/tasks/"
_PUBLIC_GITHUB_HOST = "github.com"


def provider_web_url(agent: str, transcript: Path) -> str:
    """Return the provider-native web URL captured from a PTY transcript.

    Claude's remote-control card often wraps between ``session_`` and its
    24-character identifier, with cursor-control sequences around the second
    line. Read bounded head and tail windows, strip CSI, and join only the
    whitespace inside that known URL shape. Antigravity's link is matched
    whole (see ``_AGY_WEB_URL_RE``). Codex local sessions deliberately
    return no URL: its remote-control surface is not available on the web.
    """
    shape = _CARD_SHAPES.get(agent)
    if shape is None:
        return ""
    try:
        with transcript.open("rb") as stream:
            head = stream.read(_SESSION_LINK_SCAN_BYTES)
            stream.seek(0, os.SEEK_END)
            size = stream.tell()
            tail = b""
            if size > _SESSION_LINK_SCAN_BYTES:
                stream.seek(max(0, size - _SESSION_LINK_SCAN_BYTES))
                tail = stream.read(_SESSION_LINK_SCAN_BYTES)
    except OSError as exc:
        logger.debug(f"provider link transcript read failed: {exc}")
        return ""

    text = _ANSI_CSI_RE.sub("", (head + b"\n" + tail).decode("utf-8", errors="replace"))
    match = shape.url_re.search(text)
    return shape.build(match) if match else ""


def _claude_session_url(match: "re.Match[str]") -> str:
    session_token = re.sub(r"\s+", "", match.group(1))
    return f"https://claude.ai/code/session_{session_token}"


@dataclass(frozen=True)
class _CardShape:
    """How one agent's remote-control card names its link.

    ``marker`` is a cheap byte test before a chunk is decoded, ``card_re`` the
    card's own words, ``url_re`` its link, turned into the URL by ``build``.
    """

    marker: bytes
    card_re: "re.Pattern[str]"
    url_re: "re.Pattern[str]"
    build: Callable[["re.Match[str]"], str]


_CARD_SHAPES: Dict[str, _CardShape] = {
    "claude": _CardShape(
        b"remote-control", _CLAUDE_CARD_RE, _CLAUDE_WEB_URL_RE, _claude_session_url
    ),
    "antigravity": _CardShape(
        b"Remote control on", _AGY_CARD_RE, _AGY_WEB_URL_RE, lambda m: m.group(0)
    ),
}


def agy_link_note(transcript: Path) -> str:
    """Why an agy session has no remote link, for the client's tooltip."""
    try:
        with transcript.open("rb") as stream:
            head = stream.read(_SESSION_LINK_SCAN_BYTES)
    except OSError as exc:
        logger.debug(f"agy link note transcript read failed: {exc}")
        return AGY_LINK_NOTE_PENDING
    return AGY_LINK_NOTE_SIGNED_OUT if _AGY_SIGNED_OUT in head else AGY_LINK_NOTE_PENDING


def _card_url(shape: _CardShape, transcript: Path, start: int) -> Tuple[str, int]:
    """The remote-control card's link at or after byte ``start``.

    Returns ``(url, next_start)``; ``url`` is ``""`` when no card was found,
    and ``next_start`` is where a later search resumes. Only a link that
    follows the card's own words counts: this reads the whole conversation,
    which can quote other sessions' links.
    """
    offset = start
    try:
        with transcript.open("rb") as stream:
            while True:
                stream.seek(offset)
                chunk = stream.read(_SESSION_LINK_SCAN_BYTES)
                if shape.marker in chunk:
                    text = _ANSI_CSI_RE.sub("", chunk.decode("utf-8", errors="replace"))
                    for card in shape.card_re.finditer(text):
                        match = shape.url_re.search(
                            text, card.end(), card.end() + _CARD_URL_SPAN
                        )
                        if match:
                            return shape.build(match), offset
                if len(chunk) < _SESSION_LINK_SCAN_BYTES:
                    return "", max(start, offset + len(chunk) - _CARD_OVERLAP_BYTES)
                offset += len(chunk) - _CARD_OVERLAP_BYTES
    except OSError as exc:
        logger.debug(f"provider link card search failed: {exc}")
        return "", offset


def copilot_web_base(override: str) -> str:
    """The URL a Copilot task id is appended to, or ``""`` for none.

    An ``http(s)`` override wins; otherwise the enterprise host the Copilot
    CLI is signed in to. No base means no session scan at all.
    """
    override = (override or "").strip()
    if override.startswith(("https://", "http://")):
        return override
    host = copilot_signed_in_host()
    if not host or host == _PUBLIC_GITHUB_HOST:
        return ""
    return f"https://{host}{_COPILOT_TASKS_PATH}"


def copilot_web_url(override: str, session: Dict[str, Any]) -> str:
    """``<base><Copilot task id>`` for a live Copilot session, or ``""``."""
    prefix = copilot_web_base(override)
    if not prefix:
        return ""
    sid = str(session.get("session_id") or "")
    if sid in _COPILOT_FOLDERS:
        folder = _COPILOT_FOLDERS[sid]
    else:
        folder = copilot_session_folder(session)
        if sid and (folder or copilot_match_settled(session, time.time())):
            _remember(_COPILOT_FOLDERS, sid, folder)
    task_id = copilot_task_id(folder) if folder else None
    if not task_id:
        return ""
    return f"{prefix.rstrip('/')}/{task_id}"


def attach_provider_web_urls(
    sessions: List[Dict[str, Any]], cfg: Optional[WebappConfig] = None
) -> None:
    """Enrich live full-control rows without requiring a session-host restart.

    Every row gets ``web_url`` and ``web_url_note`` keys so the client never
    has to distinguish "no link" from "field absent"; only ``kind == "pty"``
    rows are resolved: Claude's and Antigravity's from their captured
    remote-control card, Copilot's from the signed-in host (or
    ``cfg.copilot_web_url_prefix``) plus its task id. ``web_url_note`` says why
    an Antigravity session has no link, ``""`` otherwise. Blocking file IO —
    callers run it on a named pool.
    """
    copilot_override = cfg.copilot_web_url_prefix if cfg is not None else ""
    for session in sessions:
        session["web_url"] = ""
        session["web_url_note"] = ""
        if session.get("kind") != "pty":
            continue
        if session.get("agent") == "copilot":
            session["web_url"] = copilot_web_url(copilot_override, session)
            continue
        sid = str(session.get("session_id") or "")
        cached = _PROVIDER_URL_CACHE.get(sid)
        if cached:
            session["web_url"] = cached
            continue
        agent = str(session.get("agent") or "")
        transcript = audit.transcript_path(sid)
        shape = _CARD_SHAPES.get(agent)
        identity = _transcript_identity(transcript) if shape is not None and sid else None
        if identity is not None and _PROVIDER_URL_MISSES.get(sid) == identity:
            session["web_url_note"] = _PROVIDER_URL_NOTES.get(sid, "")
            continue
        url = provider_web_url(agent, transcript)
        grown = identity is not None and identity[0] > _SESSION_LINK_SCAN_BYTES
        if not url and shape is not None and grown:
            url = _late_card_url(sid, shape, transcript)
        session["web_url"] = url
        if url and sid:
            _remember(_PROVIDER_URL_CACHE, sid, url)
            _PROVIDER_URL_MISSES.pop(sid, None)
            _PROVIDER_URL_NOTES.pop(sid, None)
            continue
        if agent == "antigravity":
            session["web_url_note"] = agy_link_note(transcript)
        if identity is not None:
            _remember(_PROVIDER_URL_MISSES, sid, identity)
            if session["web_url_note"]:
                _remember(_PROVIDER_URL_NOTES, sid, session["web_url_note"])


def _late_card_url(sid: str, shape: _CardShape, transcript: Path) -> str:
    """The card link both scan windows missed, searching only unread output."""
    url, scanned = _card_url(shape, transcript, _PROVIDER_CARD_SCANNED.get(sid, 0))
    if url:
        _PROVIDER_CARD_SCANNED.pop(sid, None)
        logger.info(f"ℹ️ provider link for session {sid[:8]} found outside the scan windows")
    else:
        _remember(_PROVIDER_CARD_SCANNED, sid, scanned)
    return url


def _transcript_identity(transcript: Path) -> Optional[Tuple[int, int]]:
    """``(size, mtime_ns)`` of a PTY transcript; ``None`` when it can't be
    stat'ed, which caches nothing, so the next poll tries again."""
    try:
        st = transcript.stat()
    except OSError:
        return None
    return st.st_size, st.st_mtime_ns


def _remember(cache: Dict[str, Any], sid: str, value: Any) -> None:
    if len(cache) >= _PROVIDER_URL_CACHE_MAX:
        # Dead session ids accumulate over a long-lived tray. Drop the lot
        # rather than track recency: the cost of rebuilding is one extra scan
        # per live session, once.
        cache.clear()
    cache[sid] = value


def client_ip(request: Request) -> str:
    return request.client.host if request.client else "?"


def launch_mirror_enabled(cfg: WebappConfig) -> bool:
    """Whether a *launch* may open a PC mirror window at all.

    One source of truth for every launch path: window mirroring must be
    available (``claude_show_local_window``) and the owner must have asked for
    windows (Settings' "Open sessions in a new window",
    ``open_sessions_in_window``). Off, a session renders in the page whoever
    started it and from whatever surface. The row menu's explicit "Open in new
    window" does not come through here: it posts to ``/mirror``, which needs
    only ``claude_show_local_window``.
    """
    return bool(cfg.claude_show_local_window and cfg.open_sessions_in_window)


def should_mirror_to_pc(
    show_local_window: bool, request: Request, body: Dict[str, Any]
) -> bool:
    """Whether a PTY launch should open the PC mirror window.

    The default is to mirror; only a caller that explicitly says it will
    render the session itself skips it:

    * **Phone** — not the PC itself (``trust.is_pc_itself``: off loopback,
      or forwarded by a proxy) and no ``desktop`` flag: the PC has no window
      of its own, so mirror to one.
    * **Desktop browser** — ``desktop: true`` in the launch body: mirror to
      a dedicated, independently-closable Edge window rather
      than rendering the terminal inside the user's own browser. Rendering
      the terminal in-page here too would look redundant but is not: that
      in-page render is the very thing that lets Stop & Close tear down the
      controlling Chrome window, so the dedicated mirror window is required.
      The flag (set client-side by ``isDesktopClient``) is what distinguishes
      a desktop from a phone regardless of loopback vs tunnel.
    * **Genuine in-page loopback browser** — ``in_page: true`` in the launch
      body: the SPA itself sets this whenever it's about to
      render the session in-page (``launch-size.js``'s ``applyLaunchSizePayload`` non-desktop
      branch — a phone always takes this branch too, but the non-loopback
      check above already mirrors it before this is ever consulted). An
      *explicit* signal, not an inference from "loopback and no desktop
      flag" — that inference alone cannot tell a genuine in-page browser
      apart from every other non-browser loopback API caller (a script, the
      fleet chief orchestrator dispatching over ``127.0.0.1``), which has no
      page to render into and so must still get a window. Any other
      loopback caller — including one that sends neither
      flag — mirrors by default.

    A disposable e2e / verify-before-ship instance (``LAUNCHER_SESSION_HOST_PORT``
    set, which only autoboot does) never mirrors, whatever the caller sends —
    the rule ``/api/claude-code/sessions/<sid>/mirror`` and the orphan-mirror
    sweep both follow. Without it, every gate run's real-agent
    launch would leave a real Edge window on the user's desktop: the
    window loads the throwaway instance, can't authenticate, never reaches
    ``announceMirrorWindow`` to set its ``app-launcher-mirror-<sid>`` title
    marker, and so is invisible to both the Stop & Close and orphan sweeps.
    """
    # Imported here to avoid a module-load cycle (middleware imports nothing
    # from the routers package, but keep the dependency edge one-directional).
    from src.middleware import trust

    if not show_local_window:
        return False
    if instance_role.is_disposable():
        return False
    if bool(body.get("desktop")):
        return True
    if not trust.is_pc_itself(client_ip(request), request.headers):
        return True
    return not bool(body.get("in_page"))


async def spawn_session_or_400(
    spawn_fn: Callable[..., Dict[str, Any]], /, *args: Any, **kwargs: Any
) -> Dict[str, Any]:
    """Run ``spawn_claude_session`` off the event loop, mapping its two
    failure modes onto HTTP responses.

    The shared *head* of every session-launch route, the counterpart to
    :func:`audit_session_start_and_maybe_mirror`'s tail: six call sites
    across three routers — ``apps.py``'s Coding-tab remote + PTY launches,
    ``board.py``'s issue-start, dispatch and chief-ensure, ``life_os.py``'s
    skill launch — repeated this identical two-arm mapping verbatim, with
    only the spawn arguments differing.

    ``SessionHostError`` carries the session-host's own status through
    (``exc.status``) so a 409 "already running" doesn't flatten into a 400;
    an ``OSError`` — an unreadable project dir, a missing executable — is a
    bad request by the time it reaches here.

    ``spawn_fn`` is passed in rather than imported here so
    ``tests/conftest.py``'s per-router ``spawn_claude_session``
    monkeypatches still bite when the spawn runs on the caller's behalf —
    same contract as ``audit_mod`` / ``mirror_fn`` below.
    """
    try:
        return await run_on(SESSION_HOST, spawn_fn, *args, **kwargs)
    except SessionHostError as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc))
    except OSError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


async def spawn_launcher_session(
    spawn_fn: Callable[..., Dict[str, Any]],
    cfg: WebappConfig,
    *,
    project_dir: Path,
    name: str,
    flags: str,
    agent: str,
    rows: int,
    cols: int,
    kind: str = "pty",
    label: str = "",
) -> Tuple[Dict[str, Any], str]:
    """Spawn one launcher-owned session and return ``(session, sid)``.

    Owns the two ``cfg``-derived arguments every launch route needs
    — ``cfg.session_host_port`` and ``history_lines=cfg.terminal_history_lines``
    — plus the ``sid = str(session.get("session_id") or "")`` line that
    follows each one, so the five call sites across four routers —
    ``apps.py``'s Coding-tab PTY launch, ``board.py``'s
    issue-start and dispatch, ``board_chief.py``'s chief-ensure and
    ``life_os_spawn.py``'s skill launch — build the call through here,
    not by hand. Threading one more spawn argument
    (as ``history_lines`` itself once was) means editing this one function.

    This is deliberately **not** a ``spawn_and_audit`` that also runs
    :func:`audit_session_start_and_maybe_mirror`: only ``apps.py`` runs the
    two back to back. The other
    sites do mandatory, order-dependent work in between — ``_mark_chief_managed``,
    ``_type_into_session``, and in ``board_chief`` a ready-wait, a rename and
    the ``/chief`` send whose ordering is load-bearing (rename FIRST, then
    /chief). Collapsing the two halves would force that into callbacks.

    ``apps.py``'s **remote** branch is not a caller: it passes no
    ``rows``/``cols``/``history_lines`` at all, and widening it to send them
    would change the request it makes for no gain (the session-host's
    ``create_remote`` takes none of the three).

    ``spawn_fn`` is passed in rather than imported here for the same reason
    as :func:`spawn_session_or_400` — so ``tests/conftest.py``'s per-router
    ``spawn_claude_session`` monkeypatches still bite.
    """
    extra: Dict[str, Any] = {"history_lines": cfg.terminal_history_lines}
    if label:
        extra["label"] = label
    session = await spawn_session_or_400(
        spawn_fn,
        project_dir,
        name,
        flags,
        cfg.session_host_port,
        kind,
        agent,
        rows,
        cols,
        **extra,
    )
    return session, str(session.get("session_id") or "")


async def note_session_open(
    cfg: WebappConfig, request: Optional[Request], *, chief_dispatch: bool = False
) -> None:
    """Count one spawned session in the usage log under whoever opened it.
    Every launch path calls this once; a failed write never fails the launch."""
    await run_on(
        MISC_FILES,
        record_session_open,
        usage_db_path(),
        launch_origin(request, cfg.auth_token, chief_dispatch=chief_dispatch),
        request_device_class(request),
    )


async def audit_session_start_and_maybe_mirror(
    cfg: WebappConfig,
    request: Optional[Request],
    body: Dict[str, Any],
    *,
    sid: str,
    agent: str,
    name: str,
    project: str,
    audit_mod: Any,
    mirror_fn: Callable[[str, str], Any],
    resume: Optional[bool] = None,
    skill: Optional[str] = None,
    kind: str = "pty",
    resume_sid: Optional[str] = None,
    brief_chars: Optional[int] = None,
    mirror: bool = True,
    chief_dispatch: bool = False,
) -> None:
    """Audit a freshly spawned PTY session, then mirror it to a PC terminal
    window if appropriate — the shared tail every PTY-launch
    call site (Coding tab ``apps.py``, Board issue-start/dispatch
    ``board.py``) needs right after ``spawn_claude_session``.

    Life OS (``routers/life_os_spawn.py``) routes through here too, rather
    than carrying its own parallel copy of this tail, passing its two
    differences — the ``remote`` kind and its own ``resume_sid`` field — as
    ``kind`` / ``resume_sid``. One audit+mirror workflow, not two copies
    that would otherwise need to be kept in step by hand on every change.

    The three parameters that carry the difference all default to the PTY
    behaviour the other call sites already had: ``kind="pty"`` (the mirror
    is PTY-only — a detached session has no window to mirror),
    ``resume_sid=None`` (dropped by ``_fmt_fields``, so an audit line that
    never carried the field still doesn't) and the ``session_start`` event
    name, which a remote launch overrides with ``remote_launch``.

    ``audit_mod`` / ``mirror_fn`` must be the *caller's own* module-level
    ``audit`` / ``open_local_terminal_window`` references (not this module's)
    so ``tests/conftest.py``'s per-router monkeypatches — which stub the
    audit writer and stub the mirror spawn to keep unit tests from spawning
    real windows or writing real audit logs — still take effect when this
    helper runs on the caller's behalf.
    """
    # Both writes go off the event loop (the call site the earlier
    # event-loop sweep missed): this is the shared tail every PTY spawn
    # runs — Coding tab, Board issue-start/dispatch, and the fleet chief — so
    # a slow audit write here freezes the single-worker loop on every launch.
    await audit_off_loop(
        audit_mod.audit_event,
        "remote_launch" if kind == "remote" else "session_start",
        session=sid,
        agent=agent,
        skill=skill,
        name=name,
        project=project,
        resume=resume,
        # Which conversation was reattached — "" for a fresh launch
        # or the native picker, where no id was chosen up front. None for a
        # caller that has no such concept, and dropped from the line.
        resume_sid=resume_sid,
        # A Board issue-start dispatch brief: its size only, never
        # its content. None (no brief) is dropped from the line.
        brief_chars=brief_chars,
        # No request: the Telegram boot-time autostart, which no
        # client asked for.
        client=client_ip(request) if request is not None else "startup",
    )
    await audit_off_loop(
        audit_mod.session_log,
        sid, "start", agent=agent, skill=skill, name=name, project=project,
    )
    await note_session_open(cfg, request, chief_dispatch=chief_dispatch)
    # Mirror the session into a dedicated interactive terminal window on the
    # PC — the default for every caller; only
    # an explicit in-page loopback browser skips it (see should_mirror_to_pc),
    # and a caller passing ``mirror=False`` — the fleet chief's own Board
    # dispatch, which runs unwatched until Roberto opens it.
    # mirror_url picks loopback (auth-bypass) or the ts.net URL with explicit
    # credentials, keyed on the active cert.
    if mirror and request is not None and kind == "pty" and should_mirror_to_pc(
        launch_mirror_enabled(cfg), request, body
    ):
        # Pass sid so launcher tracks the mirror window's HWND for Stop &
        # Close to dismiss it later.
        asyncio.create_task(
            run_on(OUTBOUND, mirror_fn, mirror_url(request, cfg, sid), sid)
        )


def client_ip_ws(websocket: WebSocket) -> str:
    return websocket.client.host if websocket.client else "?"

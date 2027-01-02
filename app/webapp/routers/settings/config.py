"""Launcher config read/patch + machine status readout.

`/api/status` exposes the tunnel URL, TLS cert presence, and a
terminal-reachability hint so the SPA can explain up front when the
live terminal won't work on the current connection.
"""

from __future__ import annotations

import json
from dataclasses import asdict
from typing import Any, Dict, List, Optional, Tuple

from fastapi import APIRouter, HTTPException, Request

from app.webapp.bind import describe, state_from_env
from app.webapp.chief_explainer import explainer_payload
from app.webapp.route_pools import BOARD_FILES, OUTBOUND, run_on
from app.webapp.routers._helpers import (
    PROJECT_ROOT,
    cert_present,
    claude_flags_payload,
    maybe_json,
)
from src import boot_autostart, hub_endpoint, password, remote_power_guard, system_load
from src.agents import AGENTS, DEFAULT_AGENT, is_installed
from src.chief.autopilot import MODES as AUTOPILOT_MODES
from src.chief.autopilot import autopilot_mode, checked_mode
from src.chief.events.cap_raised import publish_cap_raised
from src.clients import hub_health, hub_url
from src.desktop import lid_keep_awake, prevent_lock
from src.launching import agy_models
from src.launching.flags import (
    build_antigravity_flags,
    build_claude_flags,
    build_codex_flags,
    build_copilot_flags,
    build_grok_flags,
    build_pi_flags,
    default_effort,
    effective_effort,
)
from src.launching.model_catalog import (
    CLAUDE_MODEL_SPECS,
    CODEX_MODEL_SPECS,
    GROK_DISPATCH_MODEL_SPECS,
    PI_MODEL_SPECS,
    catalog_payload,
)
from src.launching.presets import checked_launch_presets
from src.life_os.skill_sources import (
    MAX_SOURCES,
    SourceError,
    checked_skill_sources,
    other_sources,
)
from src.middleware import is_pc_itself, terminal_http_gate, terminal_reachability
from src.session_view.files import outbox as session_outbox
from src.snapshots.read_snapshot import ReadSnapshot
from src.usage.providers import VALID_USAGE_PROVIDERS, validate_usage_providers
from src.webapp_config import (
    MAX_CHIEF_AUTO_COMPACT_THRESHOLD,
    MAX_CHIEF_WORKER_CAP,
    MAX_LARGE_UPLOAD_MAX_MB,
    MAX_TERMINAL_HISTORY_LINES,
    MIN_CHIEF_AUTO_COMPACT_THRESHOLD,
    MIN_CHIEF_WORKER_CAP,
    MIN_LARGE_UPLOAD_MAX_MB,
    MIN_TERMINAL_HISTORY_LINES,
    VALID_CODEX_PERMISSION_MODES,
    VALID_GROK_EFFORTS,
    VALID_GROK_PERMISSION_MODES,
    VALID_PI_EFFORTS,
    VALID_PI_TRUST_MODES,
    WebappConfig,
    update_webapp_config,
)
from src.webapp_settings.chief_admission import CHIEF_ADMISSION, chief_admission_payload
from src.webapp_settings.chief_gates import chief_gates_payload
from src.webapp_settings.chief_timings import CHIEF_TIMINGS, chief_timings_payload
from src.webapp_settings.chief_triggers import checked_schedules, chief_triggers_config

router = APIRouter()


def _chief_automations_payload(cfg: WebappConfig) -> Dict[str, Any]:
    """Settings > Chief's Automations and Queue triggers switches."""
    return {
        # Queue drain, on by default; Settings > Chief's Auto-drain switch.
        "chief_auto_drain": cfg.chief_auto_drain,
        # Failed Job runs and red main-branch CI reach the chief mailbox; on by default.
        "chief_job_failures": cfg.chief_job_failures,
        "package_go_live": cfg.package_go_live,
        "chief_ci_failures": cfg.chief_ci_failures,
        # Chief automations fleet-config reads; off by default.
        "chief_job_self_heal": cfg.chief_job_self_heal,
        "chief_weekly_proposals": cfg.chief_weekly_proposals,
        "chief_ask_when_lane_free": cfg.chief_ask_when_lane_free,
        # Batch confirm by voice, on by default (src.voice_connector.guard.batching).
        "chief_voice_batch_confirm": cfg.chief_voice_batch_confirm,
        # The chief tick's close-out pass: off (default), dry-run or on.
        "chief_autopilot": autopilot_mode(cfg),
        "chief_autopilot_modes": list(AUTOPILOT_MODES),
        # The queue triggers, all off by default; schedules as the lines typed.
        **chief_triggers_config(cfg),
        # Gate routing, read-only here: saved by PUT /api/board/chief/settings.
        **chief_gates_payload(cfg),
    }


async def _read_antigravity_models() -> Dict[str, Dict[str, Any]]:
    return await run_on(OUTBOUND, agy_models.read_now)


# `agy models` goes to the network, so GET /api/config never waits for it
# (project-scaffolding docs/webapp/slow-reads.md). The lifespan fills it.
ANTIGRAVITY_MODELS = ReadSnapshot(
    "antigravity_models", _read_antigravity_models,
    max_age_s=agy_models.TTL_SECONDS, tick_s=agy_models.RETRY_SECONDS,
)


async def _antigravity_installed() -> bool:
    """Asked off the event loop: every page boot reads this route, and a PATH
    walk on a loaded box stalls every other request for as long as it takes."""
    return await run_on(OUTBOUND, is_installed, agy_models.AGENT_ID)


async def _antigravity_payload() -> Tuple[List[Dict[str, Any]], Optional[Dict[str, Any]]]:
    """Antigravity's model rows as last read, and what is known about that read;
    no rows and no reading while agy is not installed. The rows are empty while
    its list could not be read, and come from :mod:`src.launching.agy_models`,
    which a launch's own read also updates. A reading of ``unknown`` means not
    read yet (just after a start), so the page asks again."""
    if not await _antigravity_installed():
        return [], None
    reading = await ANTIGRAVITY_MODELS.read()
    return catalog_payload(agy_models.antigravity_specs(refresh=False)), reading.meta()


async def _board_dispatch_models() -> Dict[str, List[Dict[str, Any]]]:
    """Models only the Board dispatch picker adds to the shared catalog's
    choices; a provider is empty while its CLI is not on this host, which is
    looked up off the event loop like Antigravity's."""
    grok_installed = await run_on(OUTBOUND, is_installed, "grok")
    return {"grok": catalog_payload(GROK_DISPATCH_MODEL_SPECS) if grok_installed else []}


@router.get("/api/config")
async def get_config(request: Request) -> Dict[str, Any]:
    cfg: WebappConfig = request.app.state.webapp_config
    agy_catalog, agy_reading = await _antigravity_payload()
    return {
        "host": cfg.host,
        "port": cfg.port,
        "remote_access": describe(state_from_env()),  # Settings > Security: how this server was started to listen
        "projects_dir": cfg.projects_dir,
        "projects_ignore": cfg.projects_ignore,
        # Folders, besides a session's own, an agent may send Chat files from:
        # the text as typed, so Settings shows what the owner wrote.
        "outbox_scratch_roots": cfg.outbox_scratch_roots,
        # Settings > Folders: open any local file, secrets aside.
        "outbox_allow_any_local_path": cfg.outbox_allow_any_local_path,
        # Coding-row buttons the user hid — agent ids plus the
        # pseudo-id `github`. The SPA filters the row strip on this.
        "coding_hidden_agents": cfg.coding_hidden_agents,
        # The agent whose launch button stays on a project row;
        # every other visible one is a row in that row's ⋯ menu.
        "coding_favorite_agent": cfg.coding_favorite_agent,
        "coding_model_choice": cfg.coding_model_choice,
        "board_dispatch_model": cfg.board_dispatch_model,
        # Models the Projects, Skills and Board dropdowns leave out; the named model + effort presets they offer.
        "hidden_models": cfg.hidden_models, "launch_presets": cfg.launch_presets,
        **_private_lan_payload(cfg),
        # Telegram channel sessions leave the Board and session list.
        "hide_channel_sessions": cfg.hide_channel_sessions,
        # Where the SPA opens a session: the PC window, and Chat first.
        "open_sessions_in_window": cfg.open_sessions_in_window,
        "open_sessions_in_chat": cfg.open_sessions_in_chat,
        # ...and start by themselves when the webapp starts.
        "autostart_channel_sessions": cfg.autostart_channel_sessions,
        "channel_model": cfg.channel_model,
        "apps_scan_root": cfg.apps_scan_root,
        "life_os_dir": cfg.life_os_dir,
        # Settings > Skill sources: the saved sources beside Life OS, and how many the list may hold.
        "skill_sources": [source.as_dict() for source in other_sources(cfg)],
        "skill_sources_max": MAX_SOURCES,
        "fleet_config_dir": cfg.fleet_config_dir,
        "terminal_history_lines": cfg.terminal_history_lines,
        "terminal_history_lines_min": MIN_TERMINAL_HISTORY_LINES,
        "terminal_history_lines_max": MAX_TERMINAL_HISTORY_LINES,
        # The compose bar's large-file attach limit, in MB.
        "large_upload_max_mb": cfg.large_upload_max_mb,
        "large_upload_max_mb_min": MIN_LARGE_UPLOAD_MAX_MB,
        "large_upload_max_mb_max": MAX_LARGE_UPLOAD_MAX_MB,
        # Which providers the usage meter shows.
        "usage_providers": list(cfg.usage_providers),
        "usage_providers_available": list(VALID_USAGE_PROVIDERS),
        # Sonnet-tier dispatches run on Grok near Claude's weekly pace; off by default.
        "grok_auto_switch": cfg.grok_auto_switch,
        **_auto_restart_payload(cfg),
        # The chief's auto-compact threshold: percent, 0 = off.
        "chief_auto_compact_threshold": cfg.chief_auto_compact_threshold,
        "chief_auto_compact_threshold_min": MIN_CHIEF_AUTO_COMPACT_THRESHOLD,
        "chief_auto_compact_threshold_max": MAX_CHIEF_AUTO_COMPACT_THRESHOLD,
        # The lanes' compact threshold: percent, 0 = off.
        "chief_lane_compact_threshold": cfg.chief_lane_compact_threshold,
        # The chief doorbell (off by default), its fallback wake (minutes, 0 = off) and timings.
        "chief_doorbell": cfg.chief_doorbell,
        "chief_fallback_minutes": cfg.chief_fallback_minutes,
        **chief_timings_payload(cfg),
        **chief_admission_payload(cfg),
        **_chief_automations_payload(cfg),
        # The Grok Bot on/off switch; on by default.
        "grokbot_enabled": cfg.grokbot_enabled,
        **_preferences_payload(cfg),
        # The chief's model and worker cap, read-only here so the
        # Settings > Chief row can show them without a passkey prompt. Writes
        # stay on the passkey-gated PUT /api/board/chief/settings.
        "chief_model": cfg.chief_model,
        "chief_worker_cap": cfg.chief_worker_cap,
        "chief_worker_cap_scope": cfg.chief_worker_cap_scope,
        "chief_worker_cap_min": MIN_CHIEF_WORKER_CAP,
        "chief_worker_cap_max": MAX_CHIEF_WORKER_CAP,
        "claude": claude_flags_payload(cfg),
        **_agent_payloads(cfg),
        "model_catalog": {
            "claude": catalog_payload(CLAUDE_MODEL_SPECS),
            "codex": catalog_payload(CODEX_MODEL_SPECS),
            "antigravity": agy_catalog,
        },
        "antigravity_models_reading": agy_reading,
        "board_dispatch_models": await _board_dispatch_models(),
        "auth_password_set": password.is_configured(legacy=cfg.auth_password),
        # Boot-autostart toggle: live-queried, not stored in
        # webapp_config.json — the Startup-folder wrapper bat's presence
        # *is* the state, so a stale cached bool can never drift from it.
        "boot_autostart_enabled": boot_autostart.is_enabled(),
        **await _power_payloads(),
    }


@router.get("/api/config/chief-explainer")
async def get_chief_explainer(request: Request) -> Dict[str, Any]:
    """Settings > Chief > How the chief works. Read-only, and token-gated like
    ``GET /api/config``: words and numbers, no session or terminal content."""
    return await run_on(BOARD_FILES, explainer_payload, request.app.state.webapp_config)


async def _read_lid_keep_awake() -> Dict[str, Any]:
    return await run_on(OUTBOUND, lid_keep_awake.payload)


# powercfg is a subprocess that can take hundreds of ms, so GET /api/config
# answers with the last reading. ``max_age_s=0``: every read starts a new one,
# so a change made in Windows itself shows on the read after.
LID_KEEP_AWAKE = ReadSnapshot("lid_keep_awake", _read_lid_keep_awake, max_age_s=0.0, tick_s=5.0)


async def _lid_keep_awake_payload() -> Dict[str, Any]:
    """The last reading; only a read before the first one has ended waits."""
    if LID_KEEP_AWAKE.peek().value is None:
        return await LID_KEEP_AWAKE.read_fresh()
    return (await LID_KEEP_AWAKE.read()).value


async def _power_payloads() -> Dict[str, Any]:
    """Settings > the PC's power switches, queried from the machine rather than
    stored, for the same reason as boot-autostart above; a PC with no lid
    reports "unsupported"."""
    return {
        "remote_power_guard": remote_power_guard.payload(),
        "lid_keep_awake": await _lid_keep_awake_payload(),
    }


def _preferences_payload(cfg: WebappConfig) -> Dict[str, Any]:
    """Settings > Sessions, Life OS and Dictation: the browser a session window opens in,
    the skill refresh switch, what skills may do on Google Calendar (all off by default)
    and the quiet seconds that end a dictation take (0 = off).
    Also the Prevent lock switch (off by default), the stored value only, and
    Local hub: the switch, the saved address (empty = none), the address in use
    with where it came from, and this machine's own, which the one-tap button fills."""
    local = hub_endpoint.resolve()
    return {
        "llm_hub_url": cfg.llm_hub_url,
        "llm_hub_enabled": cfg.llm_hub_enabled,
        "llm_hub_in_use": asdict(hub_url.endpoint(cfg)),
        "llm_hub_local_url": local.url,
        "llm_hub_local_reason": local.reason,
        "prevent_lock": cfg.prevent_lock,
        "email_enabled": cfg.email_enabled,
        "mirror_browser": cfg.mirror_browser,
        "photo_compression": cfg.photo_compression,
        "life_os_refresh_skill_instructions": cfg.life_os_refresh_skill_instructions,
        "life_os_calendar_allow_create": cfg.life_os_calendar_allow_create,
        "life_os_calendar_allow_delete": cfg.life_os_calendar_allow_delete,
        "life_os_calendar_write_ids": cfg.life_os_calendar_write_ids,
        "dictation_auto_stop_seconds": cfg.dictation_auto_stop_seconds,
    }


def _private_lan_payload(cfg: WebappConfig) -> Dict[str, Any]:
    """Settings > Terminal: the private-network override of the Tailscale-only
    routes, and the screen view's own switch. Both off by default."""
    return {
        "terminal_allow_private_lan": cfg.terminal_allow_private_lan,
        "screen_allow_private_lan": cfg.screen_allow_private_lan,
    }


def _auto_restart_payload(cfg: WebappConfig) -> Dict[str, Any]:
    """Settings > PC load: the night auto-restart switch (off by default) and its window."""
    return {
        "process_auto_restart": cfg.process_auto_restart,
        "process_auto_restart_start": cfg.process_auto_restart_start,
        "process_auto_restart_end": cfg.process_auto_restart_end,
    }


def _agent_payloads(cfg: WebappConfig) -> Dict[str, Any]:
    """Each non-Claude agent's settings, choices and computed flags."""
    return {
    "codex": {
        "model": cfg.codex_model,
        "effort": cfg.codex_effort,
        "model_efforts": cfg.codex_model_efforts,
        "models_available": catalog_payload(CODEX_MODEL_SPECS),
        "efforts_available": list(CODEX_MODEL_SPECS[cfg.codex_model]["efforts"]),
        "permission_mode": cfg.codex_permission_mode,
        "permission_modes_available": list(VALID_CODEX_PERMISSION_MODES),
        "computed_flags": build_codex_flags(cfg),
    },
    "antigravity": {
        "skip_permissions": cfg.antigravity_skip_permissions,
        "sandbox": cfg.antigravity_sandbox,
        "computed_flags": build_antigravity_flags(cfg),
    },
    # No model/models_available: Copilot's model is not a launcher
    # setting — the CLI resolves it per launch against
    # the account, so only `/model` can report it truthfully.
    "copilot": {
        "skip_permissions": cfg.copilot_skip_permissions,
        "computed_flags": build_copilot_flags(cfg),
    },
    "pi": {
        "model": cfg.pi_model,
        # What the selected model launches at, and the two parts it is made
        # of: the owner's overrides and its catalog default.
        "effort": effective_effort("pi", cfg.pi_model, cfg),
        "model_efforts": cfg.pi_model_efforts,
        "default_effort": default_effort("pi", cfg.pi_model),
        "trust_mode": cfg.pi_trust_mode,
        "models_available": [
            {
                "value": item["value"],
                "label": item["label"],
                "available": item["available"],
                **({"unavailable_reason": item["unavailable_reason"]} if item.get("unavailable_reason") else {}),
            }
            for item in catalog_payload(PI_MODEL_SPECS)
        ],
        "efforts_available": list(VALID_PI_EFFORTS),
        "trust_modes_available": list(VALID_PI_TRUST_MODES),
        "computed_flags": build_pi_flags(cfg),
    },
    "grok": {
        "effort": cfg.grok_effort,
        "permission_mode": cfg.grok_permission_mode,
        "efforts_available": list(VALID_GROK_EFFORTS),
        "permission_modes_available": list(VALID_GROK_PERMISSION_MODES),
        "computed_flags": build_grok_flags(cfg),
    },
    }


def _fold_effort_into_overrides(
    patch: Dict[str, Any], agent: str, selected_model: str, current: Dict[str, str]
) -> None:
    """Rewrite ``patch["<agent>_effort"]`` into ``<agent>_model_efforts``: set
    the override for the co-patched (else selected) model, or clear it on an
    empty value. A no-op when the patch carries no such effort."""
    if f"{agent}_effort" not in patch:
        return
    model = str(patch.get(f"{agent}_model") or selected_model)
    overrides = dict(current)
    effort = patch.pop(f"{agent}_effort")
    if effort in (None, ""):
        overrides.pop(model, None)
    else:
        overrides[model] = str(effort)
    patch[f"{agent}_model_efforts"] = overrides


def _checked_outbox_roots(raw: Any, current: List[str]) -> List[str]:
    """The trimmed send-folder list, or a 400 naming the first entry that
    cannot be one. A stored entry (in ``current``) is forgiven a folder that
    has since gone (the default, before Claude first creates it), so that
    cannot block removing a different one; only a new entry must exist."""
    if not isinstance(raw, list) or not all(isinstance(p, str) for p in raw):
        raise HTTPException(status_code=400, detail="outbox_scratch_roots must be a list of folders")
    entries = [p.strip() for p in raw if p.strip()]
    if not entries:
        raise HTTPException(
            status_code=400,
            detail="Keep at least one folder: an empty list would bring the default back.",
        )
    for index, entry in enumerate(entries):
        try:
            session_outbox.check_root(
                entry, entries[:index], forgive_missing=entry in current
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None
    return entries


def _checked_presets(raw: Any) -> List[Dict[str, str]]:
    """The written launch presets, clean, with an id each; 400 on one the
    catalog does not offer. Checked on write only: a saved row whose model later
    leaves the catalog must still load."""
    try:
        return checked_launch_presets(raw)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


def _checked_sources(raw: Any) -> List[Dict[str, str]]:
    """The written skill sources, clean; 400 naming the row that is wrong.
    Checked on write only: a folder moved since it was saved must still load."""
    try:
        return checked_skill_sources(raw)
    except SourceError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


async def _checked_hub_url(raw: Any) -> str:
    """The hub URL to store, or a 400 saying why not: its shape first, then a
    live ``/healthz`` so a URL nothing answers on is never saved. Empty saves no
    address (src/hub_endpoint.py decides), which needs no check."""
    if not isinstance(raw, str):
        raise HTTPException(status_code=400, detail="llm_hub_url must be text")
    try:
        url = hub_url.normalize(raw)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
    if url:
        try:
            await run_on(OUTBOUND, hub_url.check, url)
        except hub_url.HubUrlError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None
    return url


def _checked_usage_providers(raw: Any) -> List[str]:
    """The written provider list in card order, whatever order the client
    sent; 400 on an unknown name. Checked here rather than in _validate: the
    loader already drops an unknown name on read, so only a write carries one."""
    try:
        validate_usage_providers(raw)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
    return [p for p in VALID_USAGE_PROVIDERS if p in raw]


# The Settings switches: a truthy string must never flip
# one ("false" is truthy in Python), so patch_config refuses anything but a bool.
_SWITCH_KEYS = (
    "terminal_allow_private_lan",
    "screen_allow_private_lan",
    "hide_channel_sessions",
    "open_sessions_in_window",
    "open_sessions_in_chat",
    "autostart_channel_sessions",
    "llm_hub_enabled",
    "chief_doorbell",
    "chief_auto_drain",
    "chief_job_failures",
    "chief_ci_failures",
    "chief_job_self_heal",
    "chief_weekly_proposals",
    "chief_ask_when_lane_free",
    "chief_voice_batch_confirm",
    "chief_trigger_label",
    "chief_trigger_ci",
    "chief_trigger_schedule",
    "package_go_live",
    "grokbot_enabled",
    "life_os_refresh_skill_instructions",
    "life_os_calendar_allow_create",
    "life_os_calendar_allow_delete",
    "grok_auto_switch",
    "process_auto_restart",
    "prevent_lock",
    "email_enabled",
    "outbox_allow_any_local_path",
)


# The settings POST /api/config may change; any other body key is ignored.
_PATCH_KEYS = frozenset({
    "terminal_allow_private_lan",
    "screen_allow_private_lan",
    "projects_dir",
    "projects_ignore",
    "outbox_scratch_roots",
    "outbox_allow_any_local_path",
    "coding_hidden_agents",
    "coding_favorite_agent",
    "coding_model_choice",
    "board_dispatch_model",
    "hidden_models",
    "launch_presets",
    "hide_channel_sessions",
    "open_sessions_in_window",
    "open_sessions_in_chat",
    "mirror_browser",
    "photo_compression",
    "autostart_channel_sessions",
    "channel_model",
    "apps_scan_root",
    "life_os_dir",
    "skill_sources",
    "fleet_config_dir",
    "llm_hub_url",
    "llm_hub_enabled",
    "terminal_history_lines",
    "large_upload_max_mb",
    "usage_providers",
    "grok_auto_switch",
    "process_auto_restart",
    "process_auto_restart_start",
    "process_auto_restart_end",
    "prevent_lock",
    "email_enabled",
    "chief_auto_compact_threshold",
    "chief_lane_compact_threshold",
    "chief_doorbell",
    "chief_fallback_minutes",
    *CHIEF_TIMINGS,
    *CHIEF_ADMISSION,
    "chief_auto_drain",
    "chief_job_failures",
    "chief_ci_failures",
    "package_go_live",
    "chief_job_self_heal",
    "chief_weekly_proposals",
    "chief_ask_when_lane_free",
    "chief_voice_batch_confirm",
    "chief_autopilot",
    "chief_trigger_label",
    "chief_trigger_label_name",
    "chief_trigger_ci",
    "chief_trigger_schedule",
    "chief_trigger_schedules",
    "grokbot_enabled",
    "life_os_refresh_skill_instructions",
    "life_os_calendar_allow_create",
    "life_os_calendar_allow_delete",
    "life_os_calendar_write_ids",
    "dictation_auto_stop_seconds",
    "claude_model",
    "claude_effort",
    "claude_verbose",
    "claude_debug",
    "claude_permission_mode",
    "antigravity_skip_permissions",
    "antigravity_sandbox",
    "codex_model",
    "codex_effort",
    "codex_permission_mode",
    "copilot_skip_permissions",
    "pi_model",
    "pi_effort",
    "pi_trust_mode",
    "grok_effort",
    "grok_permission_mode",
})


def _guard_private_lan_patch(
    request: Request, patch: Dict[str, Any], cfg: WebappConfig,
) -> None:
    """Rules for the two private-network switches, applied to ``patch`` in place.

    Turning one on loosens the terminal gate, so only a caller the terminal
    gate itself would let through may do it: the PC, or a Tailscale (or
    allowlisted) client holding the passkey token. A bearer token alone, on
    the public tunnel included, never can. Turning one off is always allowed.
    The screen switch needs the main switch on, and the main switch going off
    takes it along, so it can never stay armed behind a closed gate.
    """
    if "terminal_allow_private_lan" in patch and not patch["terminal_allow_private_lan"]:
        patch["screen_allow_private_lan"] = False
    terminal_on = patch.get("terminal_allow_private_lan", cfg.terminal_allow_private_lan)
    if patch.get("screen_allow_private_lan") and not terminal_on:
        raise HTTPException(
            status_code=400,
            detail="screen_allow_private_lan needs terminal_allow_private_lan on",
        )
    enabling = any(
        patch.get(key) and not getattr(cfg, key)
        for key in ("terminal_allow_private_lan", "screen_allow_private_lan")
    )
    if not enabling:
        return
    client_host = request.client.host if request.client else ""
    if is_pc_itself(client_host, request.headers):
        return
    refusal = terminal_http_gate(request, level="passkey")
    if refusal is not None:
        raise HTTPException(
            status_code=refusal.status_code,
            detail=json.loads(refusal.body)["detail"],
        )


def _checked_calendar_ids(raw: Any) -> List[str]:
    """The writable calendar ids, trimmed and once each, or a 400: skills write
    only to what is listed here, so a malformed list is refused, never guessed."""
    if not isinstance(raw, list) or not all(isinstance(i, str) for i in raw):
        raise HTTPException(status_code=400, detail="life_os_calendar_write_ids must be a list of ids")
    return list(dict.fromkeys(i.strip() for i in raw if i.strip()))


def _checked_trigger_schedules(raw: Any) -> List[str]:
    """The schedule lines normalised, or a 400 naming a line the chief's drain
    could not act on."""
    try:
        return checked_schedules(raw)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


def _checked_autopilot(raw: Any) -> str:
    """One of the autopilot modes, or a 400: an unknown mode is never stored."""
    try:
        return checked_mode(raw)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


def _refuse_mistyped_scalars(patch: Dict[str, Any]) -> None:
    """A 400 for a whole-number setting that is not an int (the large-file limit
    and the chief's minutes and seconds) or a switch that is not a real boolean:
    either is a client bug."""
    whole_numbers = {"large_upload_max_mb": "MB", "chief_fallback_minutes": "minutes",
                     "chief_lane_compact_threshold": "percent",
                     **{name: spec.unit for name, spec in CHIEF_TIMINGS.items()},
                     **{name: spec.unit for name, spec in CHIEF_ADMISSION.items()}}
    for key, unit in whole_numbers.items():
        value = patch.get(key)
        if key in patch and (isinstance(value, bool) or not isinstance(value, int)):
            raise HTTPException(
                status_code=400, detail=f"{key} must be a whole number of {unit}"
            )
    for key in _SWITCH_KEYS:
        if key in patch and not isinstance(patch[key], bool):
            raise HTTPException(
                status_code=400, detail=f"{key} must be true or false"
            )


# Settings whose value is checked or normalised on save, each by its own function.
_VALUE_CHECKERS = (
    ("launch_presets", _checked_presets),
    ("skill_sources", _checked_sources),
    ("usage_providers", _checked_usage_providers),
    ("life_os_calendar_write_ids", _checked_calendar_ids),
    ("chief_trigger_label_name", lambda raw: str(raw or "").strip()),
    ("chief_trigger_schedules", _checked_trigger_schedules),
    ("chief_autopilot", _checked_autopilot),
)


def _coerce_favorite_agent(patch: Dict[str, Any]) -> None:
    """The favourite agent must name a registered agent. An unknown
    id — a typo, a stale client, an agent dropped from the registry — is
    coerced to DEFAULT_AGENT rather than stored, because the row renders
    exactly one launch button and a dangling id would leave it with none."""
    if "coding_favorite_agent" in patch:
        wanted = str(patch["coding_favorite_agent"] or "").strip()
        patch["coding_favorite_agent"] = wanted if wanted in AGENTS else DEFAULT_AGENT


@router.post("/api/config")
async def patch_config(request: Request) -> Dict[str, Any]:
    cfg: WebappConfig = request.app.state.webapp_config
    body = await maybe_json(request)
    patch = {k: v for k, v in body.items() if k in _PATCH_KEYS}
    # projects_ignore is a list of patterns — coerce to a clean string
    # list so a stray scalar from the client can't corrupt the config.
    if "projects_ignore" in patch:
        raw = patch["projects_ignore"]
        patch["projects_ignore"] = [
            str(p).strip() for p in (raw or []) if str(p).strip()
        ]
    # The Chat send folders are checked on write, here, and not in
    # `_validate`: that also runs on load, where a folder deleted since it was
    # saved must not take the whole file down (`allowed_roots` skips it). The
    # text is stored as typed (`%VAR%`/`~` kept); an empty list would read as
    # unset and bring the default back, so at least one folder is required.
    if "outbox_scratch_roots" in patch:
        patch["outbox_scratch_roots"] = _checked_outbox_roots(
            patch["outbox_scratch_roots"], cfg.outbox_scratch_roots
        )
    # Same coercion for the hidden-button and hidden-model lists — a stray
    # scalar must never reach the config as anything but a clean string list.
    for key in ("coding_hidden_agents", "hidden_models"):
        if key in patch:
            patch[key] = [str(p).strip() for p in (patch[key] or []) if str(p).strip()]
    if "launch_presets" in patch:
        # A preset may name an Antigravity model, checked against the CLI's own list.
        if await _antigravity_installed():
            await run_on(OUTBOUND, agy_models.antigravity_specs)
    for key, checked in _VALUE_CHECKERS:
        if key in patch:
            patch[key] = checked(patch[key])
    if "llm_hub_url" in patch:
        patch["llm_hub_url"] = await _checked_hub_url(patch["llm_hub_url"])
    # The threshold is a whole percent. A bool is an int in Python
    # and a float would be silently truncated, so both are refused here;
    # the range itself is _validate's, which words the 400.
    if "chief_auto_compact_threshold" in patch:
        value = patch["chief_auto_compact_threshold"]
        if isinstance(value, bool) or not isinstance(value, int):
            raise HTTPException(
                status_code=400,
                detail="chief_auto_compact_threshold must be an integer percent",
            )
    _refuse_mistyped_scalars(patch)
    _guard_private_lan_patch(request, patch, cfg)
    _coerce_favorite_agent(patch)
    # Keep the compact Coding choice and the provider-specific defaults in
    # lockstep. Effort changes are remembered against the selected Codex model.
    choice = str(patch.get("coding_model_choice") or "")
    if choice.startswith("claude:"):
        patch["claude_model"] = choice.split(":", 1)[1]
    elif choice.startswith("codex:"):
        patch["codex_model"] = choice.split(":", 1)[1]
    # A `claude_effort` / `pi_effort` POST is the override for the model it
    # lands on (the co-patched model, else the selected one), never a global
    # value; an empty one clears it so the model falls back to its catalog
    # default.
    _fold_effort_into_overrides(patch, "claude", cfg.claude_model, cfg.claude_model_efforts)
    _fold_effort_into_overrides(patch, "pi", cfg.pi_model, cfg.pi_model_efforts)
    if "codex_model" in patch or "codex_effort" in patch:
        model = str(patch.get("codex_model") or cfg.codex_model)
        efforts = dict(cfg.codex_model_efforts)
        if "codex_effort" in patch:
            efforts[model] = str(patch["codex_effort"])
        else:
            patch["codex_effort"] = efforts.get(
                model, CODEX_MODEL_SPECS.get(model, {}).get("default_effort", "")
            )
        patch["codex_model_efforts"] = efforts
    try:
        new_cfg = update_webapp_config(**patch)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    request.app.state.webapp_config = new_cfg
    # A looser admission limit wakes the chief through its mailbox; the writer
    # logs and swallows its own failure, so the save never depends on it.
    await run_on(BOARD_FILES, publish_cap_raised, cfg, new_cfg)
    if "llm_hub_url" in patch or "llm_hub_enabled" in patch:
        # The cached verdict belongs to the old address (or to none).
        hub_health.invalidate()
    if "prevent_lock" in patch:
        # The loop applies the switch at once, so off releases the keep-awake request now.
        prevent_lock.poke()
    return {
        "ok": True,
        "claude_flags": build_claude_flags(new_cfg),
    }


@router.post("/api/settings/boot-autostart")
async def set_boot_autostart(request: Request) -> Dict[str, Any]:
    body = await maybe_json(request)
    enabled = bool(body.get("enabled"))
    try:
        if enabled:
            boot_autostart.enable()
        else:
            boot_autostart.disable()
    except OSError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return {"ok": True, "boot_autostart_enabled": boot_autostart.is_enabled()}


@router.post("/api/settings/lid-keep-awake")
async def set_lid_keep_awake(request: Request) -> Dict[str, Any]:
    """Set the active power plan's lid close action to Do nothing, or restore
    the values saved before. No elevation is needed, so a failure is a 400
    carrying the plain reason."""
    body = await maybe_json(request)
    change = lid_keep_awake.enable if bool(body.get("enabled")) else lid_keep_awake.disable
    try:
        await run_on(OUTBOUND, change)
    except lid_keep_awake.LidKeepAwakeError as exc:
        LID_KEEP_AWAKE.invalidate()  # a failed change may have left either value
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    after = await _read_lid_keep_awake()
    LID_KEEP_AWAKE.update(lambda _: after)
    return {"ok": True, "lid_keep_awake": after}


@router.post("/api/settings/remote-power-guard")
async def set_remote_power_guard(request: Request) -> Dict[str, Any]:
    """Try to turn the guard on or off. This webapp normally runs unelevated,
    so the usual answer is 409 carrying the elevated command to run instead."""
    body = await maybe_json(request)
    enabled = bool(body.get("enabled"))
    try:
        if enabled:
            remote_power_guard.enable()
        else:
            remote_power_guard.disable()
    except remote_power_guard.ElevationRequired as exc:
        raise HTTPException(
            status_code=409,
            detail={
                "elevation_required": True,
                "message": str(exc),
                "command": remote_power_guard.cli_command("enable" if enabled else "disable"),
            },
        ) from exc
    except OSError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"ok": True, "remote_power_guard": remote_power_guard.payload()}


def _config_error(cfg: WebappConfig) -> Optional[str]:
    """The settings banner's text, or ``None``.

    An unreadable file locks out every caller but the PC itself, so only the PC
    reads that one; a bad retention value only stops the sweep.
    """
    if cfg.load_error:
        return (
            f"{cfg.load_error}. Remote access is off until the file is fixed "
            "and the app restarted."
        )
    if cfg.retention_error:
        return (
            f"{cfg.retention_error}. No session files are deleted until the "
            "file is fixed and the app restarted."
        )
    return None


@router.get("/api/status")
async def status(request: Request) -> Dict[str, Any]:
    cfg: WebappConfig = request.app.state.webapp_config
    tunnel_file = PROJECT_ROOT / "webapp" / "last_tunnel_url.txt"
    tunnel_url: Optional[str] = None
    if tunnel_file.exists():
        try:
            tunnel_url = tunnel_file.read_text(encoding="utf-8").strip() or None
        except OSError:
            tunnel_url = None
    return {
        "projects_dir": cfg.projects_dir,
        "apps_scan_root": cfg.apps_scan_root,
        "tunnel_url": tunnel_url,
        "tls": cert_present(),
        "terminal": terminal_reachability(request),
        # Compose-bar voice dictation is available only when a
        # voice-transcriber base URL is configured. The SPA
        # greys every mic otherwise.
        "voice_dictation": bool((cfg.voice_transcriber_url or "").strip()),
        # Compose-bar screenshot OCR is available only when an OCR app
        # base URL is configured. The SPA hides the 📷 OCR
        # button otherwise — the pixel counterpart to voice_dictation.
        "screenshot_ocr": bool((cfg.photo_ocr_url or "").strip()),
        # Read-aloud hub TTS is available only when a local-llm-hub base URL
        # is configured. A cheap config-presence flag — the SPA
        # gates the 🔊 button's hub path on it before doing a live
        # /api/tts/health probe to confirm the hub is actually answering.
        "tts": bool(hub_url.base_url(cfg)),
        # The PC load sheet's IP row; null when it could not be established.
        "private_ip": system_load.private_ip(),
        # What is wrong with the settings file; null when nothing is.
        "config_error": _config_error(cfg),
    }

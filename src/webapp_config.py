"""Webapp-specific configuration loader.

Lives separately from `app_config.py` because these settings are
authored from the web UI ("Save defaults" button) and persist across
runs. The CLI also reads this file so both surfaces share one source
of truth.

Holds:
- network knobs (host, port)
- scan roots for Claude-Code projects and Apps
- the per-agent launch *settings* (model, effort, verbose, debug) for all
  registered coding agents (claude, codex, antigravity, copilot, pi, grok),
  together with the ``VALID_*`` / ``PI_MODEL_SPECS`` value sets each field
  validates against
- sibling-app loopback URLs (voice-transcriber, the OCR app, local-llm-hub)
- Life OS tab settings
- terminal display and passkey / WebAuthn config
- Pushover failure-notification credentials
- auth secrets (bearer token + login password)

Reading one field and carrying legacy keys over live in
:mod:`src.webapp_settings.loaders` and :mod:`src.webapp_settings.migrations`.

Config only — turning those settings into each agent's actual CLI argv is
launch logic, and lives in :mod:`src.launching.flags` (``build_*_flags``).
That module imports this one; never the reverse.
"""

from __future__ import annotations

import json
import logging
import os
from dataclasses import asdict, dataclass, field, replace
from dataclasses import fields as dataclass_fields
from pathlib import Path
from typing import ClassVar, Dict, Optional, Tuple
from urllib.parse import urlencode, urlparse, urlunparse

from src import runtime_files
from src._json_io import atomic_write_json, read_text_held
from src._log_once import log_once
from src.agents import DEFAULT_AGENT
from src.data_structure import default_rows
from src.launching.model_catalog import (
    CODEX_MODEL_SPECS,
    DEFAULT_HIDDEN_MODELS,
    migrate_renamed_models,
    with_visible_defaults,
)
from src.restart_window import DEFAULT_END, DEFAULT_START, validate_window
from src.usage.providers import DEFAULT_USAGE_PROVIDERS
from src.webapp_settings.chief_admission import CHIEF_ADMISSION
from src.webapp_settings.chief_gates import CHIEF_GATES, GATE_MODES, checked_hosts
from src.webapp_settings.chief_timings import CHIEF_TIMINGS, check_whole_numbers
from src.webapp_settings.chief_triggers import DEFAULT_LABEL_NAME, check_chief_triggers
from src.webapp_settings.fleet_folders import (
    default_fleet_config_dir,
    default_life_os_dir,
    default_projects_dir,
)
from src.webapp_settings.loaders import load_field, retention_problem
from src.webapp_settings.migrations import migrate_legacy_keys
from src.webapp_settings.values import (  # noqa: F401 — re-exported for webapp_config.<name> callers
    ALWAYS_ON_CLAUDE_FLAGS,
    CREDENTIAL_KEYS,
    DEFAULT_CHANNEL_MODEL,
    DEFAULT_CHIEF_AUTO_COMPACT_THRESHOLD,
    DEFAULT_CHIEF_LANE_COMPACT_THRESHOLD,
    DEFAULT_CHIEF_AUTOPILOT,
    DEFAULT_CHIEF_MODEL,
    DEFAULT_CHIEF_WORKER_CAP,
    DEFAULT_CHIEF_WORKER_CAP_SCOPE,
    DEFAULT_CLAUDE_EFFORT,
    DEFAULT_CLAUDE_MODEL,
    DEFAULT_CLAUDE_PERMISSION_MODE,
    DEFAULT_CODEX_EFFORT,
    DEFAULT_CODEX_MODEL,
    DEFAULT_CODEX_MODEL_EFFORTS,
    DEFAULT_CODEX_PERMISSION_MODE,
    DEFAULT_CODING_MODEL_CHOICE,
    DEFAULT_DICTATION_AUTO_STOP_SECONDS,
    DEFAULT_GROK_EFFORT,
    DEFAULT_GROK_PERMISSION_MODE,
    DEFAULT_HOST,
    DEFAULT_LARGE_UPLOAD_MAX_MB,
    DEFAULT_MIRROR_BROWSER,
    DEFAULT_PHOTO_COMPRESSION,
    DEFAULT_PI_EFFORT,
    DEFAULT_PI_MODEL,
    DEFAULT_PI_TRUST_MODE,
    DEFAULT_PORT,
    DEFAULT_SESSION_HOST_PORT,
    DEFAULT_TERMINAL_HISTORY_LINES,
    LEGACY_CLAUDE_MODELS,
    MAX_CHIEF_AUTO_COMPACT_THRESHOLD,
    MAX_CHIEF_LANE_COMPACT_THRESHOLD,
    MAX_CHIEF_WORKER_CAP,
    MAX_LARGE_UPLOAD_MAX_MB,
    MAX_TERMINAL_HISTORY_LINES,
    MIN_CHIEF_AUTO_COMPACT_THRESHOLD,
    MIN_CHIEF_WORKER_CAP,
    MIN_LARGE_UPLOAD_MAX_MB,
    MIN_TERMINAL_HISTORY_LINES,
    SESSION_HOST_PORT_ENV,
    VALID_CHIEF_MODELS,
    VALID_CHIEF_WORKER_CAP_SCOPES,
    VALID_CLAUDE_EFFORTS,
    VALID_CLAUDE_MODELS,
    VALID_CLAUDE_PERMISSION_MODES,
    VALID_CODEX_EFFORTS,
    VALID_CODEX_MODELS,
    VALID_CODEX_PERMISSION_MODES,
    VALID_CODING_MODEL_CHOICES,
    VALID_GROK_EFFORTS,
    VALID_GROK_PERMISSION_MODES,
    VALID_PI_EFFORTS,
    VALID_PI_MODELS,
    VALID_PI_TRUST_MODES,
    WEBAPP_CONFIG_PATH_ENV,
    check_board_dispatch_model,
    check_dictation_auto_stop,
    check_mirror_browser,
    check_photo_compression,
    is_coding_model_choice,
    valid_claude_efforts_for,
)

logger = logging.getLogger(__name__)

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG_PATH = PROJECT_ROOT / "config" / "webapp_config.json"


def _default_sessions_state_file() -> str:
    """Where fleet-config's ``session_state`` hook writes the board rows."""
    return str(Path.home() / ".claude" / "hooks" / "state" / "sessions-state.json")


def _default_chief_plan_file() -> str:
    """Where fleet-config's ``chief_ops.py plan`` writes the chief's plan."""
    return str(Path.home() / ".claude" / "hooks" / "state" / "chief-plan.json")


def _default_chief_managed_file() -> str:
    """Where fleet-config's ``chief_managed.py`` records chief-dispatched sessions."""
    return str(Path.home() / ".claude" / "hooks" / "state" / "chief-managed.json")


def _default_chief_inbox_dir() -> str:
    """The chief's mailbox directory (fleet-config ``docs/chief-mailbox.md``)."""
    return str(Path.home() / ".claude" / "hooks" / "state" / "chief-inbox")


def _default_rate_limits_file() -> str:
    """Where fleet-config's statusline writer caches the 7d usage %."""
    return str(Path.home() / ".claude" / "hooks" / "state" / "rate-limits.json")


def _default_context_filter_mode_file() -> str:
    """Where the fleet context filter's PreToolUse hook reads its machine-wide
    off/shadow/rewrite switch."""
    return str(Path.home() / ".fleet-context-filter" / "mode.json")


def _default_context_filter_log_file() -> str:
    """Where the fleet context filter appends its shadow/rewrite telemetry
    — one JSON row per hook invocation."""
    return str(Path.home() / ".fleet-context-filter" / "shadow.jsonl")


@dataclass
class WebappConfig:
    """User-authored, persisted webapp settings."""

    # Why the file on disk could not be read, so these values are all defaults;
    # "" otherwise. Not a setting, so never saved. The webapp refuses everyone
    # but the PC itself while it is set (src/middleware/unreadable_config.py).
    load_error: ClassVar[str] = ""
    # Why the file's session_retention_days is no window; "" otherwise. Not
    # saved. session_retention_days is 0 (delete nothing) while it is set.
    retention_error: ClassVar[str] = ""

    host: str = DEFAULT_HOST
    port: int = DEFAULT_PORT
    # Master folder whose direct child directories the Claude Code tab
    # lists as launchable projects.
    projects_dir: str = field(default_factory=default_projects_dir)
    # gitignore-style patterns: directory names under `projects_dir` to
    # exclude from the Claude Code tab (matched case-insensitively, `*`
    # globs honoured). VCS / build dirs are always skipped regardless.
    projects_ignore: list = field(default_factory=list)
    # Project ids (scanner slugs) the user starred as favorites in the
    # Coding tab. Favorites sort to the top of the project
    # list and can be filtered to on their own. Stored exactly like
    # `projects_ignore` — a plain string list in this same config — so the
    # feature needs no new file.
    coding_favorites: list = field(default_factory=list)
    # Agent ids whose Coding-row launch button the user hid,
    # plus the pseudo-id `github` for the repo-issues button. A *hidden*
    # list rather than a visible one so a newly registered agent shows up
    # by default and needs no config migration. Stored like
    # `coding_favorites` — a plain string list in this same config.
    coding_hidden_agents: list = field(default_factory=list)
    # Provider-qualified models the dropdowns leave out (`src.launching.model_catalog`).
    hidden_models: list = field(default_factory=lambda: list(DEFAULT_HIDDEN_MODELS))
    # Named model + effort launch shortcuts, {id, name, agent, model, effort} rows (`src.launching.presets`).
    launch_presets: list = field(default_factory=list)
    # The one agent whose launch button stays on a Coding project row.
    # Every other visible agent — and the GitHub-issues
    # button — moved into the row's ⋯ menu, so the row is three controls
    # wide on the phone instead of nine. Stored as a plain agent id;
    # `src.agents.DEFAULT_AGENT` is the default and also the fallback the
    # config router coerces an unknown id to, so a removed agent can never
    # leave a row with no launch button at all.
    coding_favorite_agent: str = DEFAULT_AGENT
    # Provider-qualified value shown in the Coding header's compact picker.
    # The provider's own model field remains the launch source of truth.
    coding_model_choice: str = DEFAULT_CODING_MODEL_CHOICE
    # The Board's "Start with" model, saved when picked; the chief's dispatch reads it
    # for a task it names no model for. "" = none saved (the Board starts on Sonnet).
    board_dispatch_model: str = ""
    # Where the Apps tab scans recursively for launcher `.bat` files.
    apps_scan_root: str = field(default_factory=default_projects_dir)
    # Folder of helper `.bat` files the Apps tab lists as its Mini apps group;
    # empty (the default) scans none and hides the group.
    mini_apps_root: str = ""
    # Skill ids the user starred on the Life OS tab, treated as
    # `coding_favorites` treats Coding projects: sorted to the top.
    life_os_favorites: list = field(default_factory=list)
    # Life OS conversations pinned above their skill's list, each `<skill>/<capture file>`.
    life_os_conversation_pins: list = field(default_factory=list)
    # Root of the Life OS checkout the Life OS tab surfaces: skills at `.claude/skills`,
    # identity at `identity`. Without the skills dir the tab shows disabled, as Coding
    # does without `projects_dir`.
    life_os_dir: str = field(default_factory=default_life_os_dir)
    # Skill packs: folders holding more Life OS skills under their own `.claude/skills`
    # (marked by a `skill-pack.toml`), read at their real path. A pack skill wins over an
    # engine skill of the same id; an unusable folder is reported `unknown`, never empty.
    life_os_packs: list = field(default_factory=list)
    # Further skill sources beside Life OS, each {id, label, skills_dir, cwd}
    # (`src.life_os.skill_sources`): a checkout's `.claude/skills` listed on the Life OS tab
    # and the folder its sessions start in. Empty means Life OS alone, as before.
    skill_sources: list = field(default_factory=list)
    # A resumed Life OS conversation re-reads its skill's instructions when
    # they changed since it last loaded them (src/life_os/skill_refresh.py).
    life_os_refresh_skill_instructions: bool = True
    # Settings > Life OS > Google Calendar. The Life OS calendar helper reads these
    # three keys from this file: both switches are off and no calendar is writable
    # unless the value reads as exactly what it should.
    life_os_calendar_allow_create: bool = False
    life_os_calendar_allow_delete: bool = False
    life_os_calendar_write_ids: list = field(default_factory=list)
    dictation_auto_stop_seconds: int = DEFAULT_DICTATION_AUTO_STOP_SECONDS
    # Root of the fleet-config checkout. The Board, sessions, Life OS conversations and
    # the fleet-chief ensure path read their hooks, state and scripts from it.
    fleet_config_dir: str = field(default_factory=default_fleet_config_dir)
    # --- Board tab -----------------------------------
    # The sessions-state file written by fleet-config's session_state hook. The board
    # reads it defensively: absent/corrupt/stale degrades to unknown, never an error.
    sessions_state_file: str = field(default_factory=_default_sessions_state_file)
    # The rate-limits cache a fleet-config statusline writer maintains — 7d Claude usage % +
    # reset time. Read defensively like sessions_state_file: absent/corrupt/stale hides the
    # Board's usage badges, never an error.
    rate_limits_file: str = field(default_factory=_default_rate_limits_file)
    # The fleet chief's plan: lanes, queue, what waits on the owner.
    # Read defensively like sessions_state_file: absent/corrupt/unsupported
    # leaves the Board's "Chief's plan" card blank, never an error.
    chief_plan_file: str = field(default_factory=_default_chief_plan_file)
    # The session-host's reaper publishes a chief ``session-end`` event for a
    # chief-managed worker that died without running a hook: the
    # registry fleet-config's ``chief_managed.py`` writes, and the mailbox
    # directory the event goes into. Read by the session-host process only.
    chief_managed_file: str = field(default_factory=_default_chief_managed_file)
    chief_inbox_dir: str = field(default_factory=_default_chief_inbox_dir)
    # --- Context filter ---------
    # The machine-wide mode switch (off/shadow/rewrite) and telemetry log the
    # fleet's PreToolUse context-filter hook reads/writes. The mode itself is
    # NOT stored here — it lives only in mode.json, so this launcher process
    # and every coding-agent session on the machine always read the one true
    # value. Read defensively like sessions_state_file / rate_limits_file:
    # absent/corrupt degrades the Settings panel, never an error.
    context_filter_mode_file: str = field(default_factory=_default_context_filter_mode_file)
    context_filter_log_file: str = field(default_factory=_default_context_filter_log_file)
    # GitHub owner whose repos the Board's gh searches span (backlog / PRs /
    # done-today). One owner covers the whole fleet.
    # handle-default-exempt: the default until config names another owner
    github_owner: str = "ferraroroberto"
    # Persisted Claude Code launch flag defaults.
    claude_model: str = DEFAULT_CLAUDE_MODEL
    # Overrides only: ``{model: effort}`` for a model whose effort the
    # owner changed. A model with no entry runs at its catalog default. The old
    # global ``claude_effort`` key is a legacy read, see webapp_settings.migrations.
    claude_model_efforts: dict = field(default_factory=dict)
    claude_verbose: bool = True
    claude_debug: bool = False
    # Permission mode for the `claude` launch — "auto" or "skip"
    # (see VALID_CLAUDE_PERMISSION_MODES).
    claude_permission_mode: str = DEFAULT_CLAUDE_PERMISSION_MODE
    # Antigravity CLI launch toggles. The CLI has
    # `--model` and `--effort`, but its model is chosen with `/model`
    # in-session, so the launcher has no model to key an effort on:
    # these two switches are the whole story.
    antigravity_skip_permissions: bool = False
    antigravity_sandbox: bool = False
    # Codex CLI launch settings. Effort is remembered per model;
    # ``codex_effort`` mirrors the currently selected model for compatibility.
    codex_model: str = DEFAULT_CODEX_MODEL
    codex_effort: str = DEFAULT_CODEX_EFFORT
    codex_model_efforts: dict = field(
        default_factory=lambda: dict(DEFAULT_CODEX_MODEL_EFFORTS)
    )
    codex_permission_mode: str = DEFAULT_CODEX_PERMISSION_MODE
    # GitHub Copilot CLI: allow-all is the only launch switch; no model
    # setting, as Copilot resolves `--model` against the account and silently
    # substitutes (`build_copilot_flags`). `copilot_web_url_prefix` only
    # overrides the Copy link base derived from the CLI's signed-in
    # enterprise host (`src/session_view/conversation/copilot_host.py`).
    copilot_skip_permissions: bool = False
    copilot_web_url_prefix: str = ""
    # Grok Build launch settings. `grok_effort` is the
    # reasoning tier (low/medium/high); `grok_permission_mode` mirrors
    # Claude's and Codex's auto/skip. No model picker — see VALID_GROK_*.
    grok_effort: str = DEFAULT_GROK_EFFORT
    grok_permission_mode: str = DEFAULT_GROK_PERMISSION_MODE
    # Pi coding agent launch settings. `pi_model` uses
    # the curated subscription-safe catalog — never
    # empty; `build_pi_flags` falls back to DEFAULT_PI_MODEL for an unknown
    # value so the launch can't slip onto a billing path. `pi_model_efforts`
    # maps to `--thinking` (default high); `pi_trust_mode` maps to `--approve` /
    # `--no-approve` (project trust, not a tool-permission gate — see
    # VALID_PI_TRUST_MODES).
    pi_model: str = DEFAULT_PI_MODEL
    # Overrides only, like ``claude_model_efforts``: ``{model: effort}``
    # sent as ``--thinking``; a model with no entry runs at its catalog default.
    pi_model_efforts: dict = field(default_factory=dict)
    pi_trust_mode: str = DEFAULT_PI_TRUST_MODE
    # --- Fleet chief ----------------------------------------
    # Settings for the standing conversational orchestrator (Board chat
    # mode). Editable from the Board's chief-settings dialog; the worker
    # cap is also read by the /chief skill over loopback.
    chief_model: str = DEFAULT_CHIEF_MODEL
    chief_worker_cap: int = DEFAULT_CHIEF_WORKER_CAP
    chief_worker_cap_scope: str = DEFAULT_CHIEF_WORKER_CAP_SCOPE
    # Auto-compact threshold in percent, 0 = off. Set in Settings'
    # Chief card; served to the chief by GET /api/board/chief-settings.
    chief_auto_compact_threshold: int = DEFAULT_CHIEF_AUTO_COMPACT_THRESHOLD
    # The lanes' counterpart, percent, 0 = off. fleet-config's lane hook reads
    # it from GET /api/board/chief/settings.
    chief_lane_compact_threshold: int = DEFAULT_CHIEF_LANE_COMPACT_THRESHOLD
    # The chief doorbell: type one fixed line into an idle chief whose mailbox
    # holds pending events. Off by default, because it types into a live session.
    chief_doorbell: bool = False
    # The launcher's fallback wake in minutes, 0 = off: it rings the chief when
    # a mailbox event, or a free slot beside queued work, has waited this long,
    # so a missed doorbell never strands it (app.webapp.chief_fallback).
    chief_fallback_minutes: int = 30
    # The chief's timings and admission limits; defaults and ranges: src.webapp_settings.
    chief_rering_seconds: int = CHIEF_TIMINGS["chief_rering_seconds"].default
    chief_reoffer_minutes: int = CHIEF_TIMINGS["chief_reoffer_minutes"].default
    chief_hold_minutes: int = CHIEF_TIMINGS["chief_hold_minutes"].default
    chief_stall_minutes: int = CHIEF_TIMINGS["chief_stall_minutes"].default
    admission_heavy_max: int = CHIEF_ADMISSION["admission_heavy_max"].default
    admission_cpu_max_pct: int = CHIEF_ADMISSION["admission_cpu_max_pct"].default
    admission_free_mem_min_gb: int = CHIEF_ADMISSION["admission_free_mem_min_gb"].default
    # Where gates may run, read by fleet-config's gate helper (webapp_settings.chief_gates).
    gate_remote_mode: str = "off"
    gate_hosts: list = field(default_factory=list)
    gate_max_local: int = CHIEF_GATES["gate_max_local"].default
    # Queue drain for unattended audit issues. On by default: the chief
    # adds them to its plan and dispatches into a free worker slot.
    # Settings > Chief turns it off; readers take auto_drain from the
    # chief settings payload.
    chief_auto_drain: bool = True
    request_budgets: dict = field(default_factory=dict)  # {class: [soft_s, hard_s]}, src/request_health; read live
    # One chief-mailbox event per failed Job run / newly red main-branch CI
    # run; on by default, written only while a chief is live.
    chief_job_failures: bool = True
    chief_ci_failures: bool = True
    # A merged runtime package bump goes live on its own: pull, install, the repo's
    # own restart (src/package_sync/golive.py). The Packages card turns it off.
    package_go_live: bool = True
    # Two switches fleet-config's chief reads over loopback from
    # GET /api/board/chief/settings; the app starts nothing for either. Off
    # by default: each lets the chief act on its own, so the owner opts in.
    chief_job_self_heal: bool = False
    chief_weekly_proposals: bool = False
    # One global switch for the chief asking the owner what to run when a worker
    # lane sits free. Off by default: an idle lane is not a reason to interrupt.
    chief_ask_when_lane_free: bool = False
    chief_voice_batch_confirm: bool = True  # outside voice_connector: see src.voice_connector.guard.batching
    # The chief tick's close-out pass (src.chief.autopilot): off, dry-run or on.
    # Checked on save only, so a hand-edited value reads as off instead of
    # failing the load.
    chief_autopilot: str = DEFAULT_CHIEF_AUTOPILOT
    # The chief's queue triggers (src.webapp_settings.chief_triggers): events
    # fleet-config's drain may turn into a queued plan row. Each is off by
    # default, because each queues work nobody asked for.
    chief_trigger_label: bool = False
    chief_trigger_label_name: str = DEFAULT_LABEL_NAME
    chief_trigger_ci: bool = False
    chief_trigger_schedule: bool = False
    chief_trigger_schedules: list = field(default_factory=list)
    # The Grok Bot feature switch. fleet-config's grokbot readers (the
    # ensure Job, the digest line, the relay) read it over loopback from
    # GET /api/board/chief/settings. On by default: the owner approved the
    # Job and the relay, and this is how he turns them off.
    grokbot_enabled: bool = True
    # Bearer token enforced when the request did NOT come from a
    # loopback IP. Empty string disables enforcement entirely.
    auth_token: str = ""
    # Optional password gate that hands the bearer token back to the browser when typed
    # correctly, so a fresh device needs no tokenised URL.
    auth_password: str = ""
    # --- interactive phone terminal ---------------------------
    # Loopback port the PTY session-host binds (never network-reachable).
    session_host_port: int = DEFAULT_SESSION_HOST_PORT
    # Extra IPs / CIDRs allowed on the terminal endpoints besides loopback and 100.64.0.0/10.
    tailnet_allowlist: list = field(default_factory=list)
    # Trust private-network addresses on the terminal routes, for a PC with no Tailscale
    # (token and passkey still apply). The screen view also needs its own switch, which
    # only takes effect while the first is on. Both off by default.
    terminal_allow_private_lan: bool = False
    screen_allow_private_lan: bool = False
    # Folders, besides a session's own, an agent may send a Chat file from (its
    # outbox, Claude's SendUserFile); %VAR% and ~ expand. Defaults to Claude's
    # scratch base; a non-empty list replaces it, an empty one reads as unset.
    # Settings > Folders > Chat file folders checks each folder on save; this
    # load stays lenient about a folder that has since gone.
    outbox_scratch_roots: list = field(default_factory=lambda: ["%TEMP%/claude"])
    # Settings > Folders > Open files anywhere: any local-drive file joins the
    # roots above, but for src.session_view.files.protected_paths. Off by default.
    outbox_allow_any_local_path: bool = False
    # Settings > Documents: the allowlist of files the reading sheet may show,
    # each {id, title, repo, path} with `repo` a folder under `projects_dir`.
    # src.documents checks a row's fields when it is used and drops a bad one,
    # so a hand edit never stops the config from loading.
    documents: list = field(default_factory=list)
    # Settings > Data structure: the databases whose tables it shows, each
    # {id, label, file} with `file` a bare name in this app's runtime-data folder.
    # src.data_structure checks a row when it is used and drops a bad one.
    data_structure: list = field(default_factory=default_rows)
    # When true, launching a session from the phone also opens an
    # interactive terminal window for it on the PC (over loopback, so it
    # bypasses the Tailscale + passkey gate). Input works from both sides.
    claude_show_local_window: bool = True
    # Whether sessions get the dedicated PC window. Off (the default), a row tap and every launch
    # (any surface, the chief and API callers included) render in the page and open no window;
    # on, a full-control session's terminal gets it. The kebab's "Open in new window" always does.
    open_sessions_in_window: bool = False
    # A session with no remembered view opens in Chat wherever Chat exists,
    # on the phone too; off restores Terminal on the phone. An explicit
    # Terminal choice and the per-session remembered view still win.
    open_sessions_in_chat: bool = True
    # Telegram channel sessions are long-lived and serve a household
    # member, so on by default they leave the Board and the Coding tab's
    # session list for one summary line (and a read-only list) — a mis-tap
    # on their Stop would cut off a person's channel. Off restores today's
    # behaviour exactly. UI-only: the sessions themselves are untouched.
    hide_channel_sessions: bool = True
    # Start every ready Telegram channel profile when the webapp starts,
    # so the bots answer again after a reboot. Off by default: it
    # launches real sessions, so an absent setting must never arm it.
    autostart_channel_sessions: bool = False
    # Model a Telegram channel session starts on when its launch names none,
    # and the one the boot-time autostart uses.
    channel_model: str = DEFAULT_CHANNEL_MODEL
    # Where a link tapped in Chat or a transcript opens when the page runs on the PC itself:
    # "chrome" (found through App Paths, else the Windows default) or "system" (the default).
    desktop_browser: str = "chrome"
    # The browser a session's PC window opens in: "chrome", "edge" or "system" (the default browser).
    mirror_browser: str = DEFAULT_MIRROR_BROWSER
    # How far the composer shrinks an attached photo: "off", "light" or "standard".
    photo_compression: str = DEFAULT_PHOTO_COMPRESSION
    # Scrollback a full-screen agent replays on reconnect; evidence: DEFAULT_TERMINAL_HISTORY_LINES.
    terminal_history_lines: int = DEFAULT_TERMINAL_HISTORY_LINES
    terminal_timing_log: bool = False  # diagnostics: keystroke timings + loop lag to slow-requests.log
    # Large-file attach limit in MB (see DEFAULT_LARGE_UPLOAD_MAX_MB).
    large_upload_max_mb: int = DEFAULT_LARGE_UPLOAD_MAX_MB
    # Usage meter providers, and the Grok auto-switch for Sonnet lanes: src/usage/.
    usage_providers: list = field(default_factory=lambda: list(DEFAULT_USAGE_PROVIDERS))
    grok_auto_switch: bool = False
    # WebAuthn relying-party identity for the passkey gate. rp_id is the
    # bare tailnet hostname (e.g. "pc.tailnet.ts.net"); origin is the full
    # https origin the phone connects to. Empty disables the passkey gate.
    webauthn_rp_id: str = ""
    webauthn_rp_name: str = "Launcher"
    webauthn_origin: str = ""
    # --- voice dictation -----------------------------------
    # Base URL of the sibling voice-transcriber webapp, whose consumable
    # session API (POST /api/sessions → /upload) transcribes a recording
    # dictated from the Coding terminal's compose bar. The webapp proxies
    # to it over loopback (verify=False on the self-signed cert), so the
    # phone never talks to it directly. Empty string disables the feature
    # (the 🎤 record button hides). Defaults to the voice-transcriber's
    # loopback HTTPS port.
    voice_transcriber_url: str = "https://127.0.0.1:8443"
    # --- screenshot OCR ------------------------------------
    # Base URL of the sibling OCR app webapp, whose consumable single-shot
    # API (POST /api/extract) returns clean text for a screenshot captured
    # from the Coding terminal's compose bar. The webapp proxies to it over
    # loopback (verify=False on the self-signed cert), so the phone never
    # talks to it directly — the pixel counterpart to voice_transcriber_url.
    # Empty string disables the feature (the 📷 OCR button hides). Defaults
    # to the OCR app loopback HTTPS port.
    photo_ocr_url: str = "https://127.0.0.1:8444"
    # --- local-llm-hub -------------------------------------
    # The hub behind read-aloud (POST /v1/audio/speech, proxied so the phone
    # never talks to it), the PC health verdict and failure summaries. The
    # address is only what the owner saved: empty leaves it to
    # src/hub_endpoint.py (environment variable, ~/.fleet/endpoints.toml,
    # default). Off is its own switch (🔊 falls back to the on-device voice).
    llm_hub_url: str = ""
    llm_hub_enabled: bool = True
    # Night auto-restart of a flagged allowlisted process (src/process_auto_restart.py): off, window HH:MM.
    process_auto_restart: bool = False
    process_auto_restart_start: str = DEFAULT_START
    process_auto_restart_end: str = DEFAULT_END
    prevent_lock: bool = False  # Settings > Prevent lock (src/desktop/prevent_lock.py): pointer nudge + keep-awake, off
    # Settings > Email through folder-explorer (src/clients/folder_explorer.py): the Chief may read mail there; off.
    email_enabled: bool = False
    # --- Screen time export to task-os ---------------------
    # Where `scripts/launcher.py usage-export` and the Screen time sheet's Send to
    # task-os put each completed day's minutes (src/usage/export.py): the
    # sibling task-os's loopback URL, the task-os person id the entries
    # belong to, and the target category as area/category slugs, resolved
    # through task-os's GET /api/time/meta on every send. The person has no
    # default, so the export stays off until it is set; the category must
    # already exist in task-os (it is never created from here).
    task_os_url: str = "https://127.0.0.1:8448"
    task_os_person: str = ""
    task_os_area: str = "work"
    task_os_category: str = "launcher"
    # --- Jobs-tab failure notifications ---------------------
    # Pushover credentials — both empty means no-op notifier (executor
    # still finalises runs identically). The master switch
    # `notify_on_failure` defaults off so the feature ships dormant.
    pushover_api_token: str = ""
    pushover_user_key: str = ""
    notify_on_failure: bool = False
    # Also fire when the consecutive-failure streak hits this count
    # (useful when single-failure pushes are muted via Pushover quiet
    # hours). 0 disables the streak fire.
    notify_failure_streak: int = 0
    # Pipe the run's output tail through the local LLM hub
    # (llm_hub_url above, claude-haiku-4-5) for a one-line
    # "what went wrong" summary prepended to the push body. Default off
    # so the issue lands without a hard dependency on the hub.
    notify_failure_summary: bool = False
    # --- Per-job Telegram failure alerts --------------------
    # Credentials for the vendored src/notify Telegram primitive. Both
    # empty means no-op — the executor still finalises runs identically.
    # Unlike notify_on_failure above (global, Pushover, every job), this
    # channel fires per job: only jobs with Job.alert_on_failure=True push
    # here, so the shared Telegram chat isn't spammed by every failure.
    telegram_bot_token: str = ""
    telegram_chat_id: str = ""
    # Optional chat for routine log lines, e.g. the nightly
    # zombie-cleanup summary — not alerts. Empty falls back to
    # telegram_chat_id, so a single-chat setup is unchanged. Failure alerts
    # never use it.
    telegram_chat_log: str = ""
    # Further chats the same bot may write to from a voice call, each a
    # {name, kind, chat_id} record; see src.voice_connector.standing.telegram_chats.
    telegram_chats: list = field(default_factory=list)
    # --- Jobs missed-fire coverage --------------------------
    # How often the webapp re-scans every scheduled job for coverage: a
    # missing/disabled Task Scheduler entry, or an elapsed slot with no run
    # record. 0 disables the background tick entirely (the `/api/jobs` badge
    # still computes lazily on poll). Deliberately *on* by default — unlike
    # the notify_* switches above it pushes nothing on its own: alerts still
    # route through notify_on_failure / Job.alert_on_failure, both opt-in.
    jobs_coverage_interval_minutes: int = 60
    # --- webapp/sessions retention --------------------------
    # THE retention window for the per-session audit trail: every
    # webapp/sessions/<id>.log and <id>.transcript whose mtime is older than
    # this many days is deleted by the webapp's daily sweep
    # (src/session_retention.py) — except files of a live session, which are
    # never removed. 0 keeps everything forever (the earlier behaviour).
    # Deliberately not patchable from the Settings API: a deleting setting is
    # edited here, by hand, or not at all.
    session_retention_days: int = 365
    # --- Job secrets ----------------------------------
    # One gitignored place for secret values, referenced from jobs.json by
    # opaque "$secret:<key>" strings resolved at fire time (src.jobs.registry.secrets):
    # a job's webhook.secret and every Job.env value draw from this dict, so a
    # rotated credential lives here and never in jobs.json. Loaded from
    # "secrets", or the legacy "webhook_secrets" key. Empty by default.
    secrets: Dict[str, str] = field(default_factory=dict)
    # --- Scoped bearer tokens, from Settings > API tokens ---
    # Salted-hash records only; each raw token is shown once and discarded.
    # api_tokens (src.auth.api_tokens): {id, label, salt, hash, scope, ...}, scope
    # "*" (like auth_token) or {"jobs": [ids]}, which fires only those jobs.
    # delegate_token (src.auth.delegate_token): {salt, hash, created_at},
    # {} = off; it may only read the Board and file issues.
    api_tokens: list = field(default_factory=list)
    delegate_token: dict = field(default_factory=dict)
    # Raw block for src.voice_connector.standing.config.parse; a field so a save keeps it.
    voice_connector: dict = field(default_factory=dict)


def _apply_session_host_override(cfg: WebappConfig) -> WebappConfig:
    """Apply the ``LAUNCHER_SESSION_HOST_PORT`` env override, if set and valid.

    The webapp subprocess reads its session-host port from config; the e2e
    pre-ship gate sets this env var so its disposable webapp connects to a
    disposable, free-port session-host rather than adopting the live :8446.
    A missing/blank/invalid value leaves the configured port
    untouched, so normal runs are unaffected.
    """
    raw = os.environ.get(SESSION_HOST_PORT_ENV, "").strip()
    if not raw:
        return cfg
    try:
        port = int(raw)
    except ValueError:
        logger.warning(
            "⚠️  ignoring non-integer %s=%r", SESSION_HOST_PORT_ENV, raw
        )
        return cfg
    if not (1 <= port <= 65535):
        logger.warning(
            "⚠️  ignoring out-of-range %s=%d", SESSION_HOST_PORT_ENV, port
        )
        return cfg
    cfg.session_host_port = port
    return cfg


def _resolve_config_path(path: Optional[Path]) -> Path:
    """Resolve the config file path: explicit arg > ``LAUNCHER_WEBAPP_CONFIG``
    env override (e2e-gate isolation) > the repo default.

    Consulted by both :func:`load_webapp_config` and
    :func:`save_webapp_config` so the override is symmetric — a process
    pointed at a temp copy reads and writes that copy, never half of each.
    """
    if path is not None:
        return Path(path)
    env = os.environ.get(WEBAPP_CONFIG_PATH_ENV, "").strip()
    if env:
        return Path(env)
    return DEFAULT_CONFIG_PATH


def _read_document(target: Path) -> object:
    """Parse the config file; a Windows editor may have saved it with a BOM."""
    return json.loads(read_text_held(target, encoding="utf-8-sig"))


def _check_replaceable(target: Path) -> dict:
    """``target``'s current document (``{}`` when there is no file); raise
    ``ValueError`` when it exists but cannot be read.

    Such a file loads as all defaults, so saving over it would replace the
    owner's values with them.
    """
    if not target.exists():
        return {}
    try:
        document = _read_document(target)
        if isinstance(document, dict):
            return document
        reason = "not a JSON object"
    except (OSError, ValueError) as exc:
        reason = type(exc).__name__
    logger.error(f"❌ Not saving over {target}: it cannot be read ({reason})")
    raise ValueError(
        f"{target.name} exists but cannot be read; fix or move it, then save again"
    )


#: Load and retention errors already logged: the file is re-read many times per process.
_logged_load_errors: set = set()


def _unreadable(target: Path, problem: str, apply_env_override: bool) -> WebappConfig:
    """Defaults for a file that is there but unreadable, marked with the reason."""
    cfg = WebappConfig()
    if apply_env_override:
        _apply_session_host_override(cfg)
    cfg.load_error = f"{target} could not be read: {problem}"
    log_once(
        _logged_load_errors, cfg.load_error, 16,
        logger.warning, "⚠️  %s; falling back to defaults", cfg.load_error,
    )
    return cfg


def load_webapp_config(
    path: Optional[Path] = None, *, apply_env_override: bool = True
) -> WebappConfig:
    """Load the webapp config, falling back to defaults if the file is missing.

    A file that is there but cannot be read also yields defaults, with
    ``load_error`` set: the default access token is empty, so a caller that
    serves the network must not read that as "no protection wanted".

    ``apply_env_override=False`` skips the ``LAUNCHER_SESSION_HOST_PORT``
    override (see :func:`_apply_session_host_override`) — used by
    :func:`update_webapp_config` so a config PATCH made against the e2e
    gate's disposable autobooted webapp (which sets that env var) can never
    bake the disposable session-host port into the real, shared
    ``config/webapp_config.json`` on save. Every other caller wants the
    override applied, hence the default.
    """
    target = _resolve_config_path(path)
    if not target.exists():
        logger.info(
            f"📂 webapp_config not found at {target}, using defaults "
            f"(file will be created when settings change)"
        )
        cfg = WebappConfig()
        return _apply_session_host_override(cfg) if apply_env_override else cfg

    try:
        raw = _read_document(target)
    # ValueError covers bad JSON and bytes that are not UTF-8.
    except (OSError, ValueError) as exc:
        return _unreadable(target, str(exc), apply_env_override)

    if not isinstance(raw, dict):
        return _unreadable(target, "it is not a JSON object", apply_env_override)

    raw = migrate_renamed_models(migrate_legacy_keys(raw, target))
    problem = retention_problem(raw)
    if problem:
        raw = {**raw, "session_retention_days": 0}

    # One generic pass over the dataclass's own field list: the dataclass is
    # the single declaration of name, type and default both directions read.
    cfg = WebappConfig(
        **{
            spec.name: load_field(spec, raw)
            for spec in dataclass_fields(WebappConfig)
        }
    )
    cfg = with_visible_defaults(cfg, VALID_CODING_MODEL_CHOICES)
    if apply_env_override:
        _apply_session_host_override(cfg)
    _validate(cfg)
    if problem:
        cfg.retention_error = f"{target}: {problem}"
        log_once(
            _logged_load_errors, cfg.retention_error, 16,
            logger.warning, "⚠️  %s; no session files are deleted until it is fixed",
            cfg.retention_error,
        )
    return cfg


def save_webapp_config(cfg: WebappConfig, path: Optional[Path] = None) -> Path:
    """Atomically write the config back to disk.

    Raises ``ValueError``, leaving the file as it is, when the existing one
    cannot be read.
    """
    target = _resolve_config_path(path)
    existing = _check_replaceable(target)
    runtime_files.make_dirs(target.parent)

    # Derived straight from the dataclass — the field list, in
    # declaration order, IS the on-disk schema. asdict() also deep-copies the
    # list/dict fields, so the writer can never alias live config state.
    payload = asdict(cfg)
    # An unusable retention value stays as written: saving the in-memory 0 over
    # it would clear the error and make "keep forever" the owner's setting.
    if retention_problem(existing):
        payload["session_retention_days"] = existing["session_retention_days"]
    atomic_write_json(target, payload)
    logger.info(f"💾 Saved webapp_config to {target}")
    return target


def update_webapp_config(**fields) -> WebappConfig:
    """Read, patch, save — convenience for the API endpoint.

    Loads the *un-overridden* on-disk config (``apply_env_override=False``)
    so a save can never bake the e2e gate's disposable
    ``LAUNCHER_SESSION_HOST_PORT`` into the real, shared
    ``config/webapp_config.json`` — that env var is a runtime-only override
    for the disposable autobooted webapp, never something to persist. The
    returned config still carries the override applied, so the caller's own
    in-process state (e.g. the running webapp's ``app.state.webapp_config``)
    keeps talking to the right session-host for the rest of that process's
    life — only the on-disk file is protected.
    """
    current = load_webapp_config(apply_env_override=False)
    patched = with_visible_defaults(replace(current, **fields), VALID_CODING_MODEL_CHOICES)
    _validate(patched)
    save_webapp_config(patched)
    # replace() builds a new object, and the file still holds the bad value.
    patched.retention_error = current.retention_error
    return _apply_session_host_override(patched)


def append_auth_token(url: str, token: Optional[str]) -> str:
    """Return ``url`` with ``?token=<token>`` appended when ``token`` is set."""
    if not token:
        return url
    parsed = urlparse(url)
    existing = parsed.query
    extra = urlencode({"token": token})
    new_query = f"{existing}&{extra}" if existing else extra
    return urlunparse(parsed._replace(query=new_query))


#: Enum-valued settings validated by plain membership — a new
#: enum field is one row here instead of a hand-written ``not in`` check, the
#: same declarative-table shape ``webapp_settings.loaders``' custom table and
#: ``middleware._TERMINAL_GUARD_RULES`` already use.
_ENUM_VALIDATIONS: Tuple[Tuple[str, Tuple[str, ...]], ...] = (
    ("claude_model", VALID_CLAUDE_MODELS),
    ("channel_model", VALID_CLAUDE_MODELS),
    ("claude_permission_mode", VALID_CLAUDE_PERMISSION_MODES),
    ("codex_model", VALID_CODEX_MODELS),
    ("codex_effort", VALID_CODEX_EFFORTS),
    ("codex_permission_mode", VALID_CODEX_PERMISSION_MODES),
    ("grok_effort", VALID_GROK_EFFORTS),
    ("grok_permission_mode", VALID_GROK_PERMISSION_MODES),
    ("pi_model", VALID_PI_MODELS),
    ("pi_trust_mode", VALID_PI_TRUST_MODES),
    ("chief_model", VALID_CHIEF_MODELS),
    ("chief_worker_cap_scope", VALID_CHIEF_WORKER_CAP_SCOPES),
    ("gate_remote_mode", GATE_MODES),
)


def _validate(cfg: WebappConfig) -> None:
    if not (1 <= cfg.port <= 65535):
        raise ValueError(f"port out of range: {cfg.port}")
    if not (1 <= cfg.session_host_port <= 65535):
        raise ValueError(f"session_host_port out of range: {cfg.session_host_port}")
    if cfg.session_host_port == cfg.port:
        raise ValueError("session_host_port must differ from the webapp port")
    if not (MIN_TERMINAL_HISTORY_LINES <= cfg.terminal_history_lines <= MAX_TERMINAL_HISTORY_LINES):
        raise ValueError(
            f"terminal_history_lines must be between {MIN_TERMINAL_HISTORY_LINES} "
            f"and {MAX_TERMINAL_HISTORY_LINES}; got {cfg.terminal_history_lines}"
        )
    if not (MIN_LARGE_UPLOAD_MAX_MB <= cfg.large_upload_max_mb <= MAX_LARGE_UPLOAD_MAX_MB):
        raise ValueError(
            f"large_upload_max_mb must be between {MIN_LARGE_UPLOAD_MAX_MB} "
            f"and {MAX_LARGE_UPLOAD_MAX_MB}; got {cfg.large_upload_max_mb}"
        )
    if not is_coding_model_choice(cfg.coding_model_choice):
        raise ValueError(
            f"coding_model_choice must be one of {VALID_CODING_MODEL_CHOICES} or an "
            f"antigravity:<model>; got {cfg.coding_model_choice!r}"
        )
    check_board_dispatch_model(cfg.board_dispatch_model)
    for field_name, allowed in _ENUM_VALIDATIONS:
        value = getattr(cfg, field_name)
        if value not in allowed:
            raise ValueError(f"{field_name} must be one of {allowed}; got {value!r}")
    if not isinstance(cfg.claude_model_efforts, dict):
        raise ValueError("claude_model_efforts must be an object")
    for model, effort in cfg.claude_model_efforts.items():
        if model not in VALID_CLAUDE_MODELS:
            raise ValueError(f"unknown Claude model in claude_model_efforts: {model!r}")
        supported = valid_claude_efforts_for(model)
        if effort not in supported:
            raise ValueError(
                f"Claude effort {effort!r} is not supported by {model}; expected one of {supported}"
            )
    if not isinstance(cfg.pi_model_efforts, dict):
        raise ValueError("pi_model_efforts must be an object")
    for model, effort in cfg.pi_model_efforts.items():
        if model not in VALID_PI_MODELS:
            raise ValueError(f"unknown Pi model in pi_model_efforts: {model!r}")
        if effort not in VALID_PI_EFFORTS:
            raise ValueError(
                f"Pi effort {effort!r} is not supported; expected one of {VALID_PI_EFFORTS}"
            )
    if not isinstance(cfg.codex_model_efforts, dict):
        raise ValueError("codex_model_efforts must be an object")
    for model, effort in cfg.codex_model_efforts.items():
        if model not in VALID_CODEX_MODELS:
            raise ValueError(f"unknown Codex model in codex_model_efforts: {model!r}")
        supported = CODEX_MODEL_SPECS[model]["efforts"]
        if effort not in supported:
            raise ValueError(
                f"Codex effort {effort!r} is not supported by {model}; expected one of {supported}"
            )
    if cfg.codex_effort not in CODEX_MODEL_SPECS[cfg.codex_model]["efforts"]:
        raise ValueError(
            f"Codex effort {cfg.codex_effort!r} is not supported by {cfg.codex_model}"
        )
    validate_window(cfg.process_auto_restart_start, cfg.process_auto_restart_end)
    for name in ("notify_failure_streak", "jobs_coverage_interval_minutes",
                 "session_retention_days", "chief_fallback_minutes"):
        if getattr(cfg, name) < 0:
            raise ValueError(f"{name} must be >= 0; got {getattr(cfg, name)}")
    if not (MIN_CHIEF_WORKER_CAP <= cfg.chief_worker_cap <= MAX_CHIEF_WORKER_CAP):
        raise ValueError(
            f"chief_worker_cap must be between {MIN_CHIEF_WORKER_CAP} and "
            f"{MAX_CHIEF_WORKER_CAP}; got {cfg.chief_worker_cap}"
        )
    check_dictation_auto_stop(cfg.dictation_auto_stop_seconds)
    check_mirror_browser(cfg.mirror_browser)
    check_photo_compression(cfg.photo_compression)
    check_whole_numbers(cfg, {**CHIEF_TIMINGS, **CHIEF_ADMISSION, **CHIEF_GATES})
    checked_hosts(cfg.gate_hosts)
    check_chief_triggers(cfg)
    threshold = cfg.chief_auto_compact_threshold
    if threshold != 0 and not (
        MIN_CHIEF_AUTO_COMPACT_THRESHOLD <= threshold <= MAX_CHIEF_AUTO_COMPACT_THRESHOLD
    ):
        raise ValueError(
            "chief_auto_compact_threshold must be 0 (off) or between "
            f"{MIN_CHIEF_AUTO_COMPACT_THRESHOLD} and "
            f"{MAX_CHIEF_AUTO_COMPACT_THRESHOLD} percent; got {threshold}"
        )
    lane = cfg.chief_lane_compact_threshold
    if not 0 <= lane <= MAX_CHIEF_LANE_COMPACT_THRESHOLD:
        raise ValueError(
            "chief_lane_compact_threshold must be 0 (off) or between "
            f"1 and {MAX_CHIEF_LANE_COMPACT_THRESHOLD} percent; got {lane}"
        )

"""Life OS Telegram channel profiles — list + launch.

Split off ``life_os.py`` the way ``life_os_conversations.py`` and
``life_os_files.py`` were: mounted from there via ``include_router``, so
``app/webapp/server.py`` still registers one ``life_os.router``.

    GET  /api/skill-repo/channels                    → the profiles + which are running,
                                                     and the setup checks
    PATCH /api/skill-repo/channels/{id}              → edit a profile's settings
                                                     (Tailscale + passkey)
    POST /api/skill-repo/channels/{id}/launch        → start (or resume) a profile's
                                                     Claude session with the
                                                     Telegram channel attached
                                                     (Tailscale + passkey)
    POST /api/skill-repo/channels/{id}/restart       → quit the running session,
                                                     confirm it is gone, start
                                                     it fresh

A profile (:mod:`src.launching.channel_profiles`) binds one Life OS skill to one Telegram
bot. The launch opens that skill exactly as the skill tile does, plus
``--channels`` and a per-profile settings file that hands the bot's state
directory to that one session. Claude only, and never detached: a detached
console carries neither the session label the one-live-session guard reads nor a
terminal to watch.

**One live session per profile.** A bot token allows one ``getUpdates`` consumer,
so a second session on the same profile would fight the first with a 409. The
guard looks the profile's label up in the session-host's live list, under a
per-profile lock so two quick taps cannot both pass it.

**Restart.** A running bot keeps the skill text, settings, hooks and
model it started with. Restart quits it and starts a fresh session under the
same lock, so a Launch can't slip in between; when the quit can't be
confirmed it starts nothing and answers 502.

**Boot-time autostart.** With ``autostart_channel_sessions`` on, the
webapp's lifespan calls :func:`autostart_channel_sessions`, which starts each
ready profile through :func:`start_channel_session` — the launch route's own
body, so the lock and the already-running refusal hold for it too. Those are
per-process, so the lifespan runs it only in the process holding the webapp's
listener, and the session-host refuses (409) a second live session on one
profile's label whoever asks.
"""

from __future__ import annotations

import asyncio
import logging
import os
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, HTTPException, Request

from app.webapp.demand_cache import DemandCache
from app.webapp.route_pools import LIFE_OS_FILES, OUTBOUND, SESSION_HOST, run_on
from app.webapp.routers._helpers import (
    audit_off_loop,
    cert_present,
    client_ip,
    maybe_json,
)
from app.webapp.routers.life_os.life_os_spawn import (
    _resolve_launch_choice,
    _spawn_skill_session,
    resolve_skill,
)
from src import audit
from src.clients import session as session_client
from src.launching import channel_health
from src.launching.channel_profiles import (
    DEFAULT_PROFILES_PATH,
    ChannelProfile,
    ProfileEditError,
    bun_available,
    env_file_present,
    label_profile_id,
    load_channel_profiles,
    plugin_installed_for,
    profile_session_label,
    profiles_file_present,
    restart_fields,
    update_channel_profile,
    write_channel_settings,
)
from src.launching.flags import build_claude_flags
from src.launching.launcher import close_mirror_window
from src.life_os.layout import LifeOsLayout
from src.safe_files.safe_redact import redact
from src.skill_repo.skills import Skill
from src.webapp_config import WebappConfig

logger = logging.getLogger(__name__)
router = APIRouter()

_launch_locks: Dict[str, asyncio.Lock] = {}

# Restart: how long a quit gets to end the old session before the
# kill, how long the kill gets, and the poll between looks.
RESTART_QUIT_WAIT_SECONDS = 15.0
RESTART_KILL_WAIT_SECONDS = 5.0
RESTART_POLL_SECONDS = 0.5

# How often the channel list is rebuilt while the Settings card is open.
CHANNELS_TICK_S = 5.0


def _profiles(request: Request) -> tuple[List[ChannelProfile], List[str]]:
    """Load the profiles; ``app.state.channel_profiles_path`` overrides the
    default file (tests point it at a temp file)."""
    return _profiles_of(request.app)


def _profiles_of(app: Any) -> tuple[List[ChannelProfile], List[str]]:
    return load_channel_profiles(getattr(app.state, "channel_profiles_path", None))


def _profile_model(cfg: WebappConfig, profile: ChannelProfile) -> str:
    """The model a bot starts on when the caller names none: its own, else the
    shared channel model."""
    return profile.model or cfg.channel_model


def _settings_fields(profile: ChannelProfile) -> Dict[str, Any]:
    """The editable settings of one profile, as the list and the edit return
    them. Never a path or a secret."""
    return {
        "id": profile.id,
        "label": profile.label,
        "skill": profile.skill,
        "relay": profile.relay,
        "resume_offer": profile.resume_offer,
        "idle_close_minutes": profile.idle_close_minutes,
        "model": profile.model,
    }


def relay_base_url(cfg: WebappConfig) -> str:
    """The loopback URL a relay-enabled bot calls this webapp on.

    Loopback, so the request is the PC itself; the relay routes still demand
    the profile's token on top of that.
    """
    return f"{'https' if cert_present() else 'http'}://127.0.0.1:{cfg.port}"


async def _live_profile_sessions(cfg: WebappConfig) -> Dict[str, Dict[str, Any]]:
    """Alive channel sessions by profile id. Raises ``SessionHostError`` when
    the host cannot be asked — callers must not read that as "none running"."""
    sessions = await run_on(
        SESSION_HOST, session_client.list_sessions, cfg.session_host_port
    )
    live: Dict[str, Dict[str, Any]] = {}
    for sess in sessions:
        pid = label_profile_id(sess.get("label"))
        if pid and sess.get("alive", True):
            live.setdefault(pid, sess)
    return live


@router.get("/api/skill-repo/channels")
async def list_channels(request: Request) -> Dict[str, Any]:
    """The configured profiles, each with the session it is running in, plus the
    setup checks the Settings card shows.

    ``running`` is ``None`` (not ``False``) for every profile when the
    session-host cannot be reached: an unknown is not "nothing running". The
    same rule holds for ``setup.plugin`` (``None`` = Claude's install record
    could not be read), for ``restart_due`` (:func:`_restart_due`) and for
    ``restart_needed`` (:func:`_restart_needed`). ``health`` is a running
    profile's plugin-server check (:mod:`src.launching.channel_health`) and
    ``needs_owner`` says the health watcher's one restart did not help. Only
    booleans and names leave here: no state directory, no path, no file
    content — ``env_present`` is a stat of the token file, which is never
    opened.

    Built off the request path: the session-host's live list and the skills
    scan can each stall, and the Settings card polls this. The answer is a
    snapshot (:class:`app.webapp.demand_cache.DemandCache`) that the lifespan
    keeps fresh while the route is read and every write below marks stale;
    ``age_seconds`` says how old it is.
    """
    answer, age_seconds = await channels_cache(request.app).get()
    return {**answer, "age_seconds": age_seconds}


def channels_cache(app: Any) -> DemandCache[Dict[str, Any]]:
    """The app's channel-list snapshot."""
    cache = getattr(app.state, "channels_cache", None)
    if cache is None:
        cache = app.state.channels_cache = DemandCache(
            "GET /api/skill-repo/channels", lambda: _build_channels(app), tick_s=CHANNELS_TICK_S,
            max_age_s=3 * CHANNELS_TICK_S,
        )
    return cache


def _mark_channels_stale(request: Request) -> None:
    """A write here changed what the list shows: its next read rebuilds."""
    channels_cache(request.app).mark_dirty()


async def _build_channels(app: Any) -> Dict[str, Any]:
    """The list's answer. File reads, the skills scan and the ``PATH`` lookup
    run on a worker thread; only the session-host call is awaited."""
    cfg: WebappConfig = app.state.webapp_config
    profiles, problems = await run_on(LIFE_OS_FILES, _profiles_of, app)
    live: Optional[Dict[str, Dict[str, Any]]] = None
    if profiles:
        try:
            live = await _live_profile_sessions(cfg)
        except session_client.SessionHostError as exc:
            logger.debug(f"channel profile session lookup failed: {exc}")
    return await run_on(LIFE_OS_FILES, _channels_answer, app, cfg, profiles, problems, live)


def _channels_answer(
    app: Any,
    cfg: WebappConfig,
    profiles: List[ChannelProfile],
    problems: List[str],
    live: Optional[Dict[str, Dict[str, Any]]],
) -> Dict[str, Any]:
    life_os_dir = Path(cfg.life_os_dir)
    skills = LifeOsLayout.from_config(cfg).skills()
    skills_by_id = {s.id: s for s in skills}
    procs = channel_health.snapshot() if live else None
    servers = channel_health.server_states([p.id for p in profiles], procs or [])
    heal = getattr(app.state, "channel_heal", None)
    now = time.time()
    rows = []
    for profile in profiles:
        sess = (live or {}).get(profile.id)
        needed, changed = _restart_needed(cfg, profile, sess)
        health, reason = channel_health.assess(
            sess, servers.get(profile.id), procs is not None, now
        )
        flagged = heal is not None and profile.id in heal.flagged
        rows.append({
            **_settings_fields(profile),
            "skill_found": profile.skill in skills_by_id,
            "env_present": env_file_present(profile),
            "running": None if live is None else bool(sess),
            "session_id": str((sess or {}).get("session_id") or ""),
            "restart_due": _restart_due(
                life_os_dir, skills_by_id.get(profile.skill), sess
            ),
            "restart_needed": needed,
            "restart_fields": changed,
            "health": health,
            "health_reason": reason,
            # The health watcher's one automatic restart did not bring the
            # plugin server back, so the owner has to look.
            "needs_owner": flagged and health != channel_health.OK,
        })
    return {
        "profiles": rows,
        "problems": problems,
        "setup": {
            "file_present": profiles_file_present(
                getattr(app.state, "channel_profiles_path", None)
            ),
            "life_os_found": life_os_dir.is_dir(),
            "bun": bun_available(),
            "plugin": plugin_installed_for(
                life_os_dir,
                getattr(app.state, "installed_plugins_path", None),
            ),
            "skills": [{"id": s.id, "name": s.name} for s in skills],
        },
    }


def _restart_needed(
    cfg: WebappConfig, profile: ChannelProfile, sess: Optional[Dict[str, Any]]
) -> tuple[Optional[bool], List[str]]:
    """Whether the profile's start-time settings (``skill``, ``relay``,
    ``model``) differ from what the running bot started with, and which.

    ``(None, [])`` when it can't be told: the bot isn't running (or the host is
    down) or the launch's record can't be read. Never ``False`` for those.
    """
    if not sess:
        return None, []
    changed = restart_fields(profile, _profile_model(cfg, profile))
    if changed is None:
        return None, []
    return bool(changed), changed


def _restart_due(
    life_os_dir: Path, skill: Optional[Skill], sess: Optional[Dict[str, Any]]
) -> Optional[bool]:
    """Whether a running bot's skill or project settings changed after its
    session started, so a Restart would pick up something new.

    The files that count are the ones a session reads only at its start: the
    skill's ``SKILL.md`` and Life OS's ``.claude/settings.json`` /
    ``settings.local.json`` (a missing settings file is skipped). The global
    ``~/.claude/settings.json`` doesn't count: it changes often across the
    fleet, so every bot would always look due. ``started_at`` is the
    session-host's epoch on this same machine, so it compares directly with
    the files' times, and a restart's new start clears the hint by itself.

    ``None`` when it can't be told: the bot isn't running (or the host is
    down), the skill isn't found, the session has no start time, or a file
    can't be read.
    """
    if not sess or skill is None:
        return None
    started = sess.get("started_at")
    if isinstance(started, bool) or not isinstance(started, (int, float)) or started <= 0:
        return None
    settings_dir = life_os_dir / ".claude"
    files = [
        (skill.skill_dir / "SKILL.md", True),
        (settings_dir / "settings.json", False),
        (settings_dir / "settings.local.json", False),
    ]
    newest = 0.0
    for path, required in files:
        try:
            newest = max(newest, path.stat().st_mtime)
        except FileNotFoundError:
            if required:
                return None
        except OSError as exc:
            logger.debug(f"restart_due: can't stat {path.name}: {exc}")
            return None
    return newest > float(started)


@router.post("/api/skill-repo/channels/{profile_id}/launch")
async def launch_channel(profile_id: str, request: Request) -> Dict[str, Any]:
    """Launch (or, with ``resume``, resume into) a profile's channel session.

    Body: ``{"model": str, "resume": bool, "rows": int, "cols": int}``. Resume
    opens Claude's native ``/resume`` picker instead of the skill, with the same
    channel flags and settings file, so the bot comes back attached to the
    conversation the picker selects.
    """
    cfg: WebappConfig = request.app.state.webapp_config
    profiles, _problems = _profiles(request)
    profile = next((p for p in profiles if p.id == profile_id), None)
    if profile is None:
        raise HTTPException(
            status_code=404, detail=f"unknown channel profile: {profile_id}"
        )
    body = await maybe_json(request)
    if str(body.get("mode") or "pty").strip().lower() == "remote":
        raise HTTPException(
            status_code=400,
            detail="Telegram channel sessions run in a terminal, not detached",
        )
    # No model named (and no legacy ``opus`` flag): the profile's own model,
    # else the channel default, never the global Claude model. An explicit
    # model still wins.
    if body.get("model") is None and "opus" not in body:
        body = {**body, "model": _profile_model(cfg, profile)}
    agent, model = _resolve_launch_choice(body)
    if agent != "claude":
        raise HTTPException(
            status_code=400,
            detail="Telegram channel sessions run on Claude only",
        )
    try:
        return await start_channel_session(
            cfg, profile, model=model, resume=bool(body.get("resume", False)),
            body=body, request=request,
        )
    finally:
        _mark_channels_stale(request)


async def start_channel_session(
    cfg: WebappConfig,
    profile: ChannelProfile,
    *,
    model: str,
    resume: bool,
    body: Dict[str, Any],
    request: Optional[Request],
) -> Dict[str, Any]:
    """Start one profile's channel session — the launch route's body, shared
    with the boot-time autostart so both go through the per-profile
    lock and the already-running refusal: never two sessions on one bot.

    ``request`` is ``None`` for the autostart, which has no client to audit
    and no one watching, so it opens no PC mirror window (as the fleet
    chief's unwatched dispatch). Refusals raise ``HTTPException``
    with the same status and detail the route returns.
    """
    life_os_dir, skill = _profile_skill(cfg, profile)
    async with _launch_locks.setdefault(profile.id, asyncio.Lock()):
        _refuse_if_running(profile, await _live_or_503(cfg, profile))
        result = await _spawn_channel(
            cfg, profile, skill, life_os_dir,
            model=model, resume=resume, body=body, request=request,
        )
    logger.info(
        f"✅ channel profile {profile.id} launched ({'resume' if resume else 'skill'})"
    )
    return {"launched": skill.id, "profile": profile.id, **result}


def _profile_skill(cfg: WebappConfig, profile: ChannelProfile) -> tuple[Path, Skill]:
    """The Life OS folder and the profile's skill, or the 400/404 refusal."""
    life_os_dir = Path(cfg.life_os_dir)
    if not life_os_dir.is_dir():
        raise HTTPException(
            status_code=400,
            detail=f"life_os_dir does not exist: {cfg.life_os_dir}",
        )
    return life_os_dir, resolve_skill(cfg, profile.skill)


async def _live_or_503(
    cfg: WebappConfig, profile: ChannelProfile
) -> Dict[str, Dict[str, Any]]:
    """The live channel sessions, or a 503: an unreachable host is never read
    as "nothing running"."""
    try:
        return await _live_profile_sessions(cfg)
    except session_client.SessionHostError as exc:
        raise HTTPException(
            status_code=503,
            detail=(
                f"Can't check whether {profile.label} is already running: "
                f"the session-host is unreachable ({redact(exc)})"
            ),
        )


def _refuse_if_running(
    profile: ChannelProfile, live: Dict[str, Dict[str, Any]]
) -> None:
    """The 409 for a profile that already has a live session."""
    running = live.get(profile.id)
    if not running:
        return
    name = running.get("name") or "session"
    logger.info(
        f"ℹ️ channel profile {profile.id} launch refused: already "
        f"running in session {str(running.get('session_id'))[:8]}"
    )
    raise HTTPException(
        status_code=409,
        detail=(
            f"{profile.label} is already running in session "
            f"“{name}” ({str(running.get('session_id') or '')[:8]}). "
            "One Telegram bot can only be attached to one session."
        ),
    )


async def _spawn_channel(
    cfg: WebappConfig,
    profile: ChannelProfile,
    skill: Skill,
    life_os_dir: Path,
    *,
    model: str,
    resume: bool,
    body: Dict[str, Any],
    request: Optional[Request],
) -> Dict[str, Any]:
    """Write the profile's settings file and spawn its session. The caller
    holds the profile's lock and has confirmed nothing is running."""
    try:
        settings_path = write_channel_settings(
            profile, relay_url=relay_base_url(cfg), model=model,
            life_os_dir=life_os_dir,
        )
    except (OSError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    base = build_claude_flags(
        cfg, model_override=model, channel_settings=settings_path
    )
    flags = f"{base} /resume" if resume else f"{base} /{skill.command}"
    return await _spawn_skill_session(
        cfg, request, life_os_dir,
        flags=flags, name=skill.name, kind="pty", agent="claude",
        model=model, resume=resume, audit_skill=skill.id, body=body,
        label=profile_session_label(profile.id), mirror=request is not None,
    )


# --- edit ----------------------------------------------------------
@router.patch("/api/skill-repo/channels/{profile_id}")
async def update_channel(profile_id: str, request: Request) -> Dict[str, Any]:
    """Change a profile's settings in ``config/channel_profiles.json``.

    Body: any of ``label``, ``skill`` (a scanned Life OS skill), ``relay``,
    ``resume_offer``, ``idle_close_minutes`` (0, 30, 60 or 120) and ``model``
    (empty = the shared channel model). Any other key is a 400 and the file is
    left as it was, as is an edit whose result would not load cleanly. Returns
    the profile's settings and the keys that actually changed. Never restarts
    the bot: ``skill``, ``relay`` and ``model`` take effect at its next start,
    which the list reports as ``restart_needed``. The audit line names the
    keys, never a value.
    """
    cfg: WebappConfig = request.app.state.webapp_config
    profiles, _problems = _profiles(request)
    if not any(p.id == profile_id for p in profiles):
        raise HTTPException(
            status_code=404, detail=f"unknown channel profile: {profile_id}"
        )
    body = await maybe_json(request)
    skill_ids = {s.id for s in LifeOsLayout.from_config(cfg).skills()}
    try:
        profile, changed = await run_on(
            LIFE_OS_FILES, update_channel_profile, profile_id, body,
            skill_ids=skill_ids,
            path=getattr(request.app.state, "channel_profiles_path", None)
            or DEFAULT_PROFILES_PATH,
        )
    except ProfileEditError as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc))
    _mark_channels_stale(request)
    await audit_off_loop(
        audit.audit_event, "channel_profile_update",
        profile=profile_id, keys=",".join(sorted(body)),
        changed=",".join(sorted(changed)), client=client_ip(request),
    )
    logger.info(
        f"✅ channel profile {profile_id} updated: "
        f"{', '.join(sorted(changed)) or 'no change'}"
    )
    return {"profile": _settings_fields(profile), "changed": changed}


# --- restart -------------------------------------------------------
@router.post("/api/skill-repo/channels/{profile_id}/restart")
async def restart_channel(profile_id: str, request: Request) -> Dict[str, Any]:
    """Quit a profile's running session and start it fresh with its skill, so
    it picks up the current SKILL.md, settings, hooks and model.

    Body: ``{"rows": int, "cols": int}``. No model: a restart always uses
    the profile's model, else ``channel_model``. A stopped profile is simply started
    (``restarted: false``). The quit, the confirmation that the old session
    is gone and the new start all run under the profile's launch lock, so a
    Launch arriving meanwhile waits and then gets the usual 409. When the old
    session can't be confirmed gone (still alive after the kill, or the host
    stopped answering), this answers 502 and starts nothing: never two
    sessions on one bot.
    """
    cfg: WebappConfig = request.app.state.webapp_config
    profiles, _problems = _profiles(request)
    profile = next((p for p in profiles if p.id == profile_id), None)
    if profile is None:
        raise HTTPException(
            status_code=404, detail=f"unknown channel profile: {profile_id}"
        )
    body = await maybe_json(request)
    try:
        return await restart_channel_session(
            cfg, profile, body=body, request=request, client=client_ip(request),
        )
    finally:
        _mark_channels_stale(request)


async def restart_channel_session(
    cfg: WebappConfig,
    profile: ChannelProfile,
    *,
    body: Dict[str, Any],
    request: Optional[Request],
    client: str,
) -> Dict[str, Any]:
    """The restart route's body, shared with the health watcher
    (:mod:`app.webapp.channel_heal`), which passes no ``request``: quit,
    confirm gone, start fresh, all under the profile's lock. Refusals raise
    ``HTTPException`` with the status and detail the route returns."""
    _agent, model = _resolve_launch_choice({"model": _profile_model(cfg, profile)})
    life_os_dir, skill = _profile_skill(cfg, profile)
    async with _launch_locks.setdefault(profile.id, asyncio.Lock()):
        running = (await _live_or_503(cfg, profile)).get(profile.id)
        old_sid = str((running or {}).get("session_id") or "")
        if old_sid:
            await _quit_and_confirm_gone(cfg, profile, old_sid)
            # The old session is gone; anything still live on this profile
            # is another session, and a start would make two.
            _refuse_if_running(profile, await _live_or_503(cfg, profile))
        logger.info(f"ℹ️ channel profile {profile.id} restart: starting fresh")
        result = await _spawn_channel(
            cfg, profile, skill, life_os_dir,
            model=model, resume=False, body=body, request=request,
        )
    new_sid = str((result.get("session") or {}).get("session_id") or "")
    await audit_off_loop(
        audit.audit_event, "channel_restart",
        profile=profile.id, old_session=old_sid, session=new_sid, client=client,
    )
    logger.info(
        f"✅ channel profile {profile.id} "
        f"{'restarted' if old_sid else 'started (was not running)'} "
        f"in session {new_sid[:8]}"
    )
    return {
        "launched": skill.id, "profile": profile.id,
        "restarted": bool(old_sid), **result,
    }


async def _wait_until_gone(port: int, sid: str, wait_s: float) -> bool:
    """Poll the session until it is gone or no longer alive, at most
    ``wait_s``. ``False`` means still alive at the deadline; an unreachable
    host raises ``SessionHostError`` (a 404 is the session gone)."""
    deadline = time.monotonic() + wait_s
    while True:
        try:
            info = await run_on(SESSION_HOST, session_client.get_session, port, sid)
        except session_client.SessionHostError as exc:
            if exc.status == 404:
                return True
            raise
        if not info.get("alive", True):
            return True
        if time.monotonic() >= deadline:
            return False
        await asyncio.sleep(RESTART_POLL_SECONDS)


async def stop_until_gone(
    port: int, sid: str, mode: str, wait_s: float, what: str
) -> bool:
    """Send one stop of ``mode`` (``quit`` or ``kill``) and poll until the
    session is gone, at most ``wait_s``. ``True`` when it is gone (or already
    was), ``False`` when still alive at the deadline; raises
    ``SessionHostError`` when the host stops answering while it is polled.
    Shared by the bot restart and the relay's stop, which only ever quits."""
    try:
        await run_on(SESSION_HOST, session_client.stop, port, sid, mode)
    except session_client.SessionHostError as exc:
        if exc.status == 404:
            logger.info(f"ℹ️ {what}: session {sid[:8]} already gone at {mode}")
            return True
        # The poll below decides: a stop that timed out may still land.
        logger.info(
            f"ℹ️ {what}: {mode} of {sid[:8]} answered {exc.status} ({exc}); checking"
        )
    else:
        logger.info(f"ℹ️ {what}: {mode} sent to {sid[:8]}")
    return await _wait_until_gone(port, sid, wait_s)


async def _quit_and_confirm_gone(
    cfg: WebappConfig, profile: ChannelProfile, sid: str
) -> None:
    """Quit the session, escalating to one kill; return only once it is
    confirmed gone, else raise the 502 that keeps a restart from starting."""
    port = cfg.session_host_port
    # The PC mirror window, as the Coding stop route closes it. Best effort.
    try:
        await run_on(OUTBOUND, close_mirror_window, sid)
    except Exception as exc:  # noqa: BLE001
        logger.warning(f"⚠️ mirror window close raised for {sid[:8]}: {exc}")
    started = time.monotonic()
    what = f"channel profile {profile.id} restart"
    failed = (
        f"Couldn't confirm {profile.label} stopped; it was not started again."
    )
    for mode, wait_s in (
        ("quit", RESTART_QUIT_WAIT_SECONDS), ("kill", RESTART_KILL_WAIT_SECONDS),
    ):
        try:
            gone = await stop_until_gone(port, sid, mode, wait_s, what)
        except session_client.SessionHostError as exc:
            logger.warning(
                f"⚠️ {what}: session-host stopped answering while {sid[:8]} "
                f"was stopping ({exc}); not starting"
            )
            raise HTTPException(
                status_code=502,
                detail=f"{failed} The session-host stopped answering ({redact(exc)}).",
            )
        if gone:
            logger.info(
                f"ℹ️ {what}: {sid[:8]} confirmed gone after "
                f"{time.monotonic() - started:.1f}s"
            )
            return
        if mode == "quit":
            logger.info(
                f"ℹ️ {what}: {sid[:8]} still alive after {wait_s:.0f}s; "
                "kill escalated"
            )
    logger.warning(f"⚠️ {what}: {sid[:8]} still alive after the kill; not starting")
    raise HTTPException(
        status_code=502, detail=f"{failed} It is still running after a kill."
    )


# --- boot-time autostart -----------------------------------------
# A reboot (a forced Windows update) kills every channel session, and the
# launcher comes back at log-on without them. With the setting on, the
# lifespan starts each ready profile once. The session-host may still be
# booting when the webapp is, so the start waits for it — bounded, logged.
AUTOSTART_HOST_WAIT_SECONDS = 180.0
AUTOSTART_HOST_POLL_SECONDS = 3.0


async def _wait_for_session_host(cfg: WebappConfig) -> bool:
    """Poll the session-host until it answers, at most
    ``AUTOSTART_HOST_WAIT_SECONDS``. ``False`` means it never did."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + AUTOSTART_HOST_WAIT_SECONDS
    while True:
        try:
            await run_on(
                SESSION_HOST, session_client.list_sessions, cfg.session_host_port
            )
            return True
        except session_client.SessionHostError as exc:
            if loop.time() >= deadline:
                logger.warning(
                    f"⚠️ Telegram autostart: session-host still unreachable "
                    f"after {AUTOSTART_HOST_WAIT_SECONDS:.0f}s ({exc}); "
                    "no channel session started"
                )
                return False
        await asyncio.sleep(AUTOSTART_HOST_POLL_SECONDS)


def _autostart_blocker(
    cfg: WebappConfig, installed_plugins_path: Optional[Path]
) -> Optional[str]:
    """Why no profile can start at all, or ``None`` when the shared checks
    pass. The plugin record's unknown (``None``) blocks too: a start the
    launcher could not confirm would only fail inside the session."""
    life_os_dir = Path(cfg.life_os_dir)
    if not life_os_dir.is_dir():
        return "the Life OS folder was not found"
    if not bun_available():
        return "Bun is not on PATH"
    plugin = plugin_installed_for(life_os_dir, installed_plugins_path)
    if plugin is None:
        return "the Telegram plugin's install record could not be read"
    if not plugin:
        return "the Telegram plugin is not installed for Life OS"
    return None


async def autostart_channel_sessions(
    cfg: WebappConfig,
    *,
    profiles_path: Optional[Path] = None,
    installed_plugins_path: Optional[Path] = None,
) -> List[str]:
    """Start every ready profile that has no live session; return the ids
    started. Never raises: each skip is one info line naming why, and one
    profile failing never stops the others."""
    started: List[str] = []
    try:
        profiles, problems = load_channel_profiles(profiles_path)
        for problem in problems:
            logger.info(f"ℹ️ Telegram autostart: profile file: {problem}")
        if not profiles:
            logger.info("ℹ️ Telegram autostart: no channel profiles to start")
            return started
        blocker = _autostart_blocker(cfg, installed_plugins_path)
        if blocker:
            logger.info(
                f"ℹ️ Telegram autostart: skipped all {len(profiles)} "
                f"profile(s): {blocker}"
            )
            return started
        skill_ids = {s.id for s in LifeOsLayout.from_config(cfg).skills()}
        ready: List[ChannelProfile] = []
        for profile in profiles:
            if profile.skill not in skill_ids:
                why = f"its skill {profile.skill!r} was not found"
            elif not env_file_present(profile):
                why = "its token file (.env) is missing"
            else:
                ready.append(profile)
                continue
            logger.info(
                f"ℹ️ Telegram autostart: profile {profile.id} skipped: {why}"
            )
        if not ready:
            return started
        logger.info(
            f"ℹ️ Telegram autostart: waiting for the session-host to start "
            f"{len(ready)} profile(s)"
        )
        if not await _wait_for_session_host(cfg):
            return started
    except Exception:  # noqa: BLE001 — never take the lifespan down
        logger.exception("❌ Telegram autostart failed before any launch")
        return started

    for profile in ready:
        try:
            result = await start_channel_session(
                cfg, profile, model=_profile_model(cfg, profile), resume=False,
                body={},
                request=None,
            )
        except HTTPException as exc:
            # 409 is the already-running refusal: that bot is fine as it is.
            logger.info(
                f"ℹ️ Telegram autostart: profile {profile.id} skipped: "
                f"{exc.detail}"
            )
            continue
        except Exception:  # noqa: BLE001 — one profile never stops the others
            logger.exception(
                f"❌ Telegram autostart: profile {profile.id} failed to start"
            )
            continue
        sid = str((result.get("session") or {}).get("session_id") or "")
        logger.info(
            f"✅ Telegram autostart: profile {profile.id} started in "
            f"session {sid[:8]} (webapp pid {os.getpid()})"
        )
        started.append(profile.id)
    return started

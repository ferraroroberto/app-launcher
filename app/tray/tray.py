"""System-tray launcher — owns the webapp + optional Cloudflare tunnel.

Mobile-first design means there's no real desktop UI to surface; the
tray exists so launching `tray.bat` brings the webapp up alongside
Windows login without keeping a console window open.

Menu:
    Open launcher              — open the local URL in the default browser
    Copy local URL             — clipboard the local URL
    Copy Tailscale URL         — clipboard https://<tailscale-host>:8445?token=…
    Copy Cloudflare URL        — clipboard the public URL with ?token=…
    Restart webapp             — stop + start so a new pull is picked up
    Status                     — popup with webapp state
    --
    Quit                       — stop the webapp and exit

Split off a single-file god-module (``/codebase-audit``): Tailscale CLI
discovery + hostname resolution live in :mod:`app.tray.tailscale`, and the
Registered Trays sequential autostart boot sequence lives in
:mod:`app.tray.registered_trays` — both pure functions with no ``TrayApp``
state, imported here rather than owning their own copy of the logic.
"""

from __future__ import annotations

import datetime
import logging
import shutil
import subprocess
import sys
import threading
import time
import webbrowser
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

from app.tray import registered_trays, tailscale
from app.tray.escalation import Escalation
from app.tray.self_heal import (
    ReplacementExited,
    RestartBudget,
    SelfHealer,
    should_heal_webapp,
)
from app.tray.single_instance import SingleInstance
from app.tray.voice_connector import VoiceConnectorProcess
from app.tray.watchdog import (
    DEFAULT_FAILURES_TO_ALERT,
    BreadcrumbLog,
    HealthWatchdog,
    RespawnGuard,
    RespawnOutcome,
    stop_process_tree,
)
from app.webapp.manager import (
    HEALTH_ANSWERING,
    HEALTH_BOUND_NOT_ANSWERING,
    HEALTH_TLS_REJECTED,
    HEALTH_UNCONFIRMED,
    OWNERSHIP_OURS,
    PROBE_HOST,
    WebappManager,
    load_config,
)
from src import AppConfig, runtime_files
from src._tunnel_config import read_tunnel_hostname
from src.launching import ps_script, tray_helper
from src.launching.child_stop import stop_child
from src.launching.process_checkout import FOREIGN, OURS, port_owner
from src.monitoring import failure_evidence, log_window
from src.notify import TelegramNotifier
from src.subprocess_flags import NO_WINDOW, NO_WINDOW_NEW_GROUP
from src.webapp_config import append_auth_token, load_webapp_config

logger = logging.getLogger(__name__)

# A public name this PC resolves every day; only asked to see whether DNS answers.
KNOWN_HOST = "github.com"

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
REQUIREMENTS = PROJECT_ROOT / "requirements.txt"
TUNNEL_URL_FILE = PROJECT_ROOT / "webapp" / "last_tunnel_url.txt"
TUNNEL_CONFIG_PATH = PROJECT_ROOT / "webapp" / "cloudflared.yml"
# The tray runs windowless (pythonw) with no console to log to, so the
# Tailscale lookup leaves a breadcrumb here when it can't resolve a host.
TS_DEBUG_LOG = PROJECT_ROOT / "webapp" / "tailscale_debug.log"
# Same reason: the health watchdog leaves its wedge/recovery
# breadcrumbs here — the only durable trail of *when* :8445 stopped answering.
WATCHDOG_LOG = PROJECT_ROOT / "webapp" / "watchdog.log"
# Where the detached session-host's own stdout/stderr lands. It is
# spawned re-parented out of this tray's subtree and has no console, so this
# file is the only place its logging can go.
SESSION_HOST_LOG = PROJECT_ROOT / "webapp" / "session-host.log"
# Two missed 60 s probes before the session-host counts as gone: a tray
# restart or an operator's deliberate reclaim-then-start is over well inside
# that, so the watchdog never races a human respawning it.
SESSION_HOST_FAILURES_TO_ALERT = 2
# Bound on one tray_lifecycle.ps1 reclaim (a PowerShell cold start, a CIM
# query and a Stop-Process): an admitted guess with room over the few
# seconds it normally takes, so a hung PowerShell cannot stall the caller.
RECLAIM_TIMEOUT_S = 10
# Bound on `clip` copying a short URL or token into the clipboard: it returns in
# milliseconds, so a wedged clipboard owner must not freeze the tray menu thread.
CLIP_TIMEOUT_S = 10
# How long a stopped webapp's process gets to leave the process table before a
# forced restart reads it as having survived.
STOPPED_WAIT_S = 5.0

# The loopback PTY session-host. It is a *linked-but-independent* child:
# it hosts the user's Coding PTYs and MUST survive a
# `tray.bat --restart`. So it is spawned detached (re-parented out of the tray
# subtree) and adopted on start by its own port, and that port is excluded
# from tray.bat's reclaim sweep. 8446 is only the *default* — the real,
# user-editable value is ``load_webapp_config().session_host_port``
# (README.md "session_host_port"). Never hardcode the port value as a
# separate definition here alongside ``src/webapp_config.py``'s
# ``DEFAULT_SESSION_HOST_PORT`` and ``app/webapp/session_host/server.py``'s
# ``DEFAULT_PORT`` — a second definition can drift from the configured
# value, leaving the tray adopting/reclaiming the wrong port and silently
# spawning a duplicate session-host on every start. Always call
# :func:`_session_host_port` fresh rather than caching a module constant.


def _session_host_port() -> int:
    """The configured session-host port — read fresh, never cached, so a
    change to the ``session_host_port`` setting takes effect on the tray's
    very next start/stop of the process."""
    return load_webapp_config().session_host_port


def _reclaim_port(port: int) -> Optional[str]:
    """Kill whatever process of THIS repo's .venv listens on ``port``.
    Returns ``None`` on success, else why it could not.

    Reuses the canonical tray_lifecycle.ps1 `reclaim` action (the same
    one tray.bat --restart uses for the webapp port) instead of
    hand-rolling the venv-scoped kill, so a sibling app's process is never
    touched. The helper comes from :func:`src.launching.tray_helper.resolve`: the shared
    copy fleet-config installs, else this repo's vendored one, the same
    order tray.bat uses. With neither, the answer says so instead of
    reporting a failed reclaim.
    """
    helper = tray_helper.resolve()
    if helper.path is None:
        return helper.missing_reason()
    tray_ps = helper.path
    try:
        # run_script, not -File: an AllSigned or Restricted policy refuses the unsigned helper.
        returncode = ps_script.run_script(
            tray_ps,
            ["reclaim", "-VenvDir", str(PROJECT_ROOT / ".venv"), "-Ports", str(port)],
            timeout=RECLAIM_TIMEOUT_S,
        )
    except Exception as exc:  # noqa: BLE001
        return f"reclaim of :{port} failed: {exc}"
    if returncode != 0:
        return f"tray_lifecycle.ps1 reclaim exited {returncode}"
    return None


def _build_icon():
    """Lazy import pystray + Pillow so plain CLI use doesn't drag them in."""
    from PIL import Image

    tray_ico = PROJECT_ROOT / "assets" / "tray" / "app-launcher.ico"
    if tray_ico.exists():
        return Image.open(tray_ico)
    icon_path = PROJECT_ROOT / "app" / "webapp" / "static" / "icons" / "icon-512.png"
    if icon_path.exists():
        return Image.open(icon_path)
    return Image.new("RGB", (32, 32), (74, 138, 243))


def _clipboard_copy(text: str) -> bool:
    """Best-effort cross-platform clipboard. Returns True on success."""
    if sys.platform == "win32":
        try:
            p = subprocess.run(
                ["clip"],
                input=text,
                text=True,
                check=False,
                encoding="utf-8",
                creationflags=NO_WINDOW,
                timeout=CLIP_TIMEOUT_S,
            )
            return p.returncode == 0
        except subprocess.TimeoutExpired:
            logger.warning(f"⚠️ clip did not finish within {CLIP_TIMEOUT_S}s; nothing was copied")
        except OSError as exc:
            logger.debug(f"clip failed: {exc}")
    return False


def _breadcrumb(path: Path, msg: str) -> None:
    """Append a timestamped breadcrumb line to ``path`` (best-effort)."""
    try:
        runtime_files.make_dirs(path.parent)
        stamp = datetime.datetime.now().isoformat(timespec="seconds")
        with runtime_files.open_for_write(path, "a", encoding="utf-8") as fh:
            fh.write(f"{stamp} {msg}\n")
    except OSError:
        pass


def _ts_debug(msg: str) -> None:
    """Append a breadcrumb to the Tailscale debug log (best-effort)."""
    logger.debug(f"tailscale: {msg}")
    _breadcrumb(TS_DEBUG_LOG, msg)


def _wd_log(msg: str) -> None:
    """Append a breadcrumb to the watchdog log (best-effort, rolled to ``.1`` past 1 MB)."""
    BreadcrumbLog(WATCHDOG_LOG).write(msg)


def _notify(title: str, message: str) -> None:
    """Show a Windows toast notification when available; log otherwise."""
    logger.info(f"🔔 {title}: {message}")
    if sys.platform != "win32":
        return
    try:
        from winotify import Notification  # type: ignore

        toast = Notification(app_id="Launcher", title=title, msg=message)
        toast.show()
    except Exception as exc:  # noqa: BLE001
        logger.debug(f"winotify failed: {exc}")


def _alert(title: str, message: str) -> None:
    """Send one message to the owner's Telegram; a toast when that cannot be done.
    Never raises: a restart is waiting on the caller."""
    try:
        cfg = load_webapp_config()
        TelegramNotifier(cfg.telegram_bot_token, cfg.telegram_chat_id).send_text(f"{title}\n\n{message}")
    except Exception as exc:  # noqa: BLE001 -- an unreadable config or an unreachable Telegram falls back to the toast
        _wd_log(f"ALERT not sent by Telegram, shown as a toast instead ({type(exc).__name__}: {exc}): {title}")
        _notify(title, message)
        return
    _wd_log(f"ALERT sent by Telegram: {title}")


class TrayApp:
    """Owns the webapp + tunnel + session-host lifecycle behind the tray icon.

    Promoted from a pile of closures sharing mutable state via single-key
    dict boxes (a workaround for closures' lack of `nonlocal` rebinding) to
    a class with real instance attributes and bound methods — same
    behavior, independently readable/testable state.
    """

    # True while a restart installs packages: nothing listens then, and that is
    # no reason to alert or to restart a second time.
    _preparing = False
    # The failed install already alerted, so a retry on every restart stays quiet.
    _alerted_install = ""

    def __init__(self, app_config: AppConfig, instance: SingleInstance) -> None:
        # `instance` is intentionally kept referenced for the tray's
        # lifetime (released in quit_app); the OS frees the named mutex on
        # process exit either way, but an early GC would free it sooner.
        self.app_config = app_config
        self.instance = instance
        self.manager = WebappManager(load_config(app_config.webapp))
        self.tunnel_hostname = read_tunnel_hostname(TUNNEL_CONFIG_PATH)
        self.tunnel_proc: Optional[subprocess.Popen] = None
        self.starter_exc: Optional[Exception] = None
        self.voice_connector = VoiceConnectorProcess(notify=_wd_log)

        # Health watchdog: a wedged uvicorn still LISTENs, so
        # only a real /healthz round-trip can tell "up" from "hung". A
        # webapp that stays failing is restarted by the bounded self-heal;
        # a one-shot start that found the port held would otherwise leave it
        # dead until someone ran tray.bat --restart by hand.
        self.watchdog_stop = threading.Event()
        # Owns the one webapp child this tray spawned: a slow boot (a child
        # still importing, port not yet bound) must never be answered with a
        # second spawn, which would leave two copies sharing the port.
        self.respawn_guard = RespawnGuard(_wd_log)
        budget = RestartBudget()
        self.webapp_healer = SelfHealer(
            "webapp", self._restart_webapp_for_heal, budget, _wd_log
        )
        self.escalation = Escalation(
            self._force_restart_webapp, budget, _wd_log, _alert, self._capture_evidence
        )
        self.watchdog = HealthWatchdog(
            probe=self._probe_webapp,
            on_wedge=self._on_webapp_wedge,
            on_recover=self._on_webapp_recover,
            on_failing=self._heal_webapp,
        )
        # The session-host is watched for "nothing listening" only. A
        # listening session-host may be holding live PTYs however slowly it
        # answers, so this never kills one: it only respawns a dead one.
        self.session_host_healer = SelfHealer(
            "session-host", self._start_session_host, RestartBudget(), _wd_log
        )
        self.session_host_watchdog = HealthWatchdog(
            probe=lambda: registered_trays.port_listening(_session_host_port()),
            on_wedge=self._on_session_host_down,
            on_recover=self._on_session_host_recover,
            failures_to_alert=SESSION_HOST_FAILURES_TO_ALERT,
            on_failing=self._heal_session_host,
        )

    # -- session-host lifecycle -------------------------------------------

    def _start_session_host(self) -> str:
        """Bring up the loopback PTY session-host, ADOPTING one that already
        survived a tray restart instead of spawning a duplicate.

        Linked-but-independent: it hosts the user's
        Coding PTYs, which MUST survive `tray.bat --restart`. So it is spawned
        DETACHED via `cmd /c start` — re-parented out of this tray's process
        subtree so `taskkill /T` cannot reach it. (DETACHED_PROCESS /
        CREATE_NEW_PROCESS_GROUP do NOT escape /T — it walks the parent-child PID
        tree; only re-parenting does. Verified empirically.) Its port is also
        excluded from tray.bat's reclaim sweep. We keep no Popen handle — the
        session-host is managed by port identity (adopt on start, reclaim on
        Quit), not by parentage.

        Returns a short outcome line for the watchdog log.
        """
        port = _session_host_port()
        if registered_trays.port_listening(port):
            # Nothing is spawned or stopped either way: the port is taken and the host may hold
            # live sessions. A host from another checkout is named, never reported as adopted.
            owner = port_owner(port, PROJECT_ROOT)
            if owner.state == FOREIGN:
                msg = f"session-host {owner.detail}, not this checkout; not adopted"
                logger.error(f"❌ {msg}")
                _notify("Session host belongs to another checkout", msg)
                return f"refused the session-host on :{port}: {msg}"
            if owner.state != OURS:
                logger.warning(f"⚠️  session-host on :{port}: checkout not confirmed ({owner.detail})")
                return f"left the session-host on :{port} in place, checkout not confirmed: {owner.detail}"
            logger.info(f"🔗 Adopting running session-host on :{port} ({owner.detail})")
            return f"adopted the session-host already listening on :{port}"
        # `start` launches the child and cmd exits, orphaning it out of this
        # tray's subtree; /b keeps it windowless (the pythonw child is windowless
        # anyway). CREATE_NO_WINDOW hides the transient cmd.
        cmd = [
            "cmd", "/c", "start", "", "/b",
            sys.executable, str(PROJECT_ROOT / "scripts" / "launcher.py"), "session-host",
            "--port", str(port),
        ]
        # Log to a file, not DEVNULL. The CLI configures logging with a
        # bare `logging.basicConfig()` — default handler, stderr — so pointing
        # stderr at DEVNULL silently discarded every session-host log line,
        # including the WARNING `run_git` emits explaining exactly why a build
        # identity failed to resolve. That is how this process ran for 8 days
        # reporting `git_sha: "unknown"` with the reason unrecoverable.
        # Appended, so a restart keeps the prior boot's context.
        try:
            SESSION_HOST_LOG.parent.mkdir(parents=True, exist_ok=True)
            log_handle = open(SESSION_HOST_LOG, "a", encoding="utf-8", errors="replace")
        except OSError as exc:
            # Never let a log target block the session-host from starting — the
            # PTY host matters more than its diagnostics.
            logger.warning(f"⚠️  session-host log unavailable ({exc}); falling back to DEVNULL")
            log_handle = None
        kw: dict = dict(
            cwd=str(PROJECT_ROOT),
            stdout=log_handle if log_handle is not None else subprocess.DEVNULL,
            stderr=subprocess.STDOUT if log_handle is not None else subprocess.DEVNULL,
            creationflags=NO_WINDOW,
        )
        try:
            subprocess.Popen(cmd, **kw)
        except OSError as exc:
            logger.warning(f"⚠️  session-host failed to launch: {exc}")
            _notify("Session host", f"Failed to start: {exc}")
            return f"failed to launch the session-host: {exc}"
        finally:
            # The child inherited its own duplicate of the handle; close the
            # tray's copy so this long-lived process isn't pinning the file.
            if log_handle is not None:
                log_handle.close()
        logger.info(f"🧩 session-host spawned detached on :{port} (log: {SESSION_HOST_LOG})")
        return f"spawned a detached session-host on :{port}"

    def _stop_session_host(self) -> None:
        """Stop the session-host on an explicit Quit. It is detached (no Popen
        handle), so reclaim it by its owned port (see :func:`_reclaim_port`)."""
        port = _session_host_port()
        if not registered_trays.port_listening(port):
            return
        logger.info(f"🛑 Stopping session-host on :{port}")
        error = _reclaim_port(port)
        if error is not None:
            msg = f"{error} — session-host on :{port} may still be running"
            logger.warning(f"⚠️  {msg}")
            _notify("Session host stop failed", msg)

    # -- webapp lifecycle ----------------------------------------------------

    def _start(self) -> None:
        # Registered Trays are independent services that do not need this
        # webapp to be ready: a failed ready-wait (a slow cold-boot uvicorn
        # import past startup_timeout_seconds) must not skip them, and must
        # leave its reason in registered_trays.log.
        try:
            self._start_webapp(restart=False)
            _notify("Launcher webapp ready", self.manager.base_url)
        except Exception as exc:  # noqa: BLE001
            self.starter_exc = exc
            logger.error(f"❌ webapp start failed: {exc}")
            registered_trays._log_breadcrumb(
                f"webapp start failed ({type(exc).__name__}: {exc}) "
                "— launching autostart entries anyway"
            )
            _notify("Launcher start failed", str(exc))
        try:
            registered_trays.launch_all(stop=self.watchdog_stop)
        except Exception as exc:  # noqa: BLE001 — launch_all must never raise; belt-and-braces
            logger.error(f"❌ Registered Trays launch failed: {exc}")
            registered_trays._log_breadcrumb(f"launch_all raised: {exc}")

    def _start_webapp(self, *, restart: bool) -> None:
        """Start (or restart) the webapp and wait for it, reporting the child to
        the respawn guard the moment it exists.

        The guard learns the pid before the readiness wait, so a wait that times
        out leaves a tracked child behind, never an anonymous one a later
        respawn would stack a second copy next to.
        """
        if restart or self.manager.probe_health() != HEALTH_ANSWERING:
            self._sync_requirements()
        if restart:
            self.manager.restart(wait=False)
        else:
            self.manager.start(wait=False)
        pid = self.manager.child_pid()
        if pid is None:
            return  # adopted a healthy webapp: nothing of ours to track or wait on
        self.respawn_guard.track(pid)
        self.manager.wait_until_ready()

    def _sync_requirements(self) -> None:
        """Bring the packages in line with requirements.txt; the webapp starts whatever comes of it."""
        self._preparing = True
        try:
            # Imported here: a `git pull` typed by hand can leave a .venv whose fleet-helpers has no
            # `sync_requirements`, and that must cost the install, never the tray.
            from src.self_update import SYNC_FAILED, SYNC_OK, sync_requirements

            result = sync_requirements(REQUIREMENTS)
        except ImportError as exc:
            self._install_failed(f"The installed fleet-helpers is too old to check them ({exc}). "
                                 "Run: .venv\\Scripts\\python.exe -m pip install -r requirements.txt")
            return
        finally:
            self._preparing = False
        if result.state == SYNC_FAILED:
            self._install_failed(result.detail)
        elif result.state != SYNC_OK:
            _wd_log(f"REQUIREMENTS {result.state}: {result.detail}")

    def _install_failed(self, detail: str) -> None:
        """Log a failed package check every time, alert the owner once per cause."""
        _wd_log(f"REQUIREMENTS failed: {detail}")
        if detail != self._alerted_install:
            self._alerted_install = detail
            _alert("Launcher packages not updated", f"The webapp starts on what is installed. {detail}")

    def _spawn_webapp(self) -> int:
        """The guard's spawn: start the child and return its pid before readiness."""
        self.manager.start(wait=False)
        pid = self.manager.child_pid()
        if pid is None:
            code = self.manager.child_exit_code()
            if code is not None:
                raise ReplacementExited(f"the new webapp exited at once with code {code}")
            raise RuntimeError("no webapp child was spawned (a healthy webapp was adopted)")
        return pid

    def _probe_webapp(self) -> bool:
        """The watchdog's probe: every verdict but a healthy one leaves a line."""
        verdict = self.manager.probe()
        if verdict.health == HEALTH_ANSWERING:
            return True
        logger.info(f"ℹ️ webapp probe: {verdict.text()}")
        _wd_log(f"PROBE webapp {verdict.text()}")
        return False

    def _on_webapp_wedge(self, failures: int) -> None:
        if self._preparing:
            _wd_log(f"webapp down while its packages install ({failures} failed probes)")
            self.watchdog.rearm()
            return
        if self.respawn_guard.is_starting():
            # Our own child is still booting: not a wedge, so no alert and no heal.
            _wd_log(
                f"webapp pid {self.respawn_guard.pid} still starting "
                f"({failures} failed probes)"
            )
            self.watchdog.rearm()
            return
        health = self.manager.probe_health()
        if health == HEALTH_TLS_REJECTED:
            msg = (
                f"webapp on :{self.manager.config.port} is serving, but the tray rejected its TLS "
                f"({failures} consecutive probes) — not restarted, its health is not confirmed"
            )
            logger.warning(f"⚠️ {msg}")
            _wd_log(f"TLS-REJECTED {msg}")
            _notify("Launcher webapp not confirmed", msg)
            return
        msg = (
            f"webapp on :{self.manager.config.port} stopped answering /healthz "
            f"({failures} consecutive probes, health={health}, "
            f"{self._webapp_exit_detail()}) — self-heal restarts it if it stays down"
        )
        logger.error(f"❌ {msg}")
        _wd_log(f"WEDGE {msg}")
        _notify("Launcher webapp unresponsive", msg)

    def _on_webapp_recover(self) -> None:
        self.webapp_healer.recovered()
        self.escalation.recovered()
        self.respawn_guard.mark_healthy()
        msg = f"webapp on :{self.manager.config.port} answering /healthz again"
        logger.info(f"✅ {msg}")
        _wd_log(f"RECOVERED {msg}")
        _notify("Launcher webapp recovered", msg)

    def _webapp_exit_detail(self) -> str:
        code = self.manager.child_exit_code()
        if code is not None:
            return f"spawned webapp process exited with code {code}"
        if self.manager.status().ownership == OWNERSHIP_OURS:
            return "spawned webapp process still running"
        return "exit code unknown (no live child of this tray)"

    def _heal_webapp(self, failures: int) -> None:
        """Watchdog ``on_failing``: restart the webapp once it is due, by force
        when an earlier restart did not bring it back."""
        if not self.manager.config.enabled or self._preparing:
            return
        health = self.manager.probe_health()
        if health == HEALTH_ANSWERING:
            return
        self.escalation.failing(failures)
        if health == HEALTH_TLS_REJECTED:
            return
        if self.escalation.on_failing(health, failures):
            return
        if not should_heal_webapp(health, failures, DEFAULT_FAILURES_TO_ALERT):
            return
        if self.respawn_guard.is_starting():
            return  # a child we spawned is still booting; a restart would stack a copy
        if self.webapp_healer.attempt(
            f"{failures} failed probes, health={health}, {self._webapp_exit_detail()}"
        ):
            self.escalation.heal_ran(self.webapp_healer.last_error)
            if self.webapp_healer.last_error is not None:
                self.escalation.on_failing(health, failures)

    def _restart_webapp_for_heal(self) -> str:
        """Free the webapp port the way tray.bat --restart does, then start fresh."""
        port = self.manager.config.port
        self.escalation.before_restart()
        health = self.manager.probe_health()
        if health in (HEALTH_ANSWERING, HEALTH_TLS_REJECTED):
            return f"skipped: the webapp is there after all (health={health})"
        if health == HEALTH_BOUND_NOT_ANSWERING:
            self._stop_wedged_webapp()
        if self.manager.probe_health() == HEALTH_BOUND_NOT_ANSWERING:
            error = _reclaim_port(port)
            if error is not None:
                raise RuntimeError(f"could not reclaim :{port}: {error}")
        self._sync_requirements()
        previous = self.respawn_guard.pid
        # Readiness is the watchdog probe's job, not this restart's: a wait that
        # times out would drop the child's pid and let the next spawn double it.
        if self.respawn_guard.respawn(self._spawn_webapp) is RespawnOutcome.STARTING:
            return f"refused: webapp pid {self.respawn_guard.pid} is still starting"
        stopped = "" if previous is None else f"stopped webapp pid {previous}, "
        return f"{stopped}spawned webapp pid {self.respawn_guard.pid}"

    def _stop_wedged_webapp(self) -> None:
        """Stop the wedge this tray spawned. Never raises: the port reclaim and the
        respawn guard behind it still have to run, and so does the replacement."""
        _wd_log(f"STOP webapp pid {self.manager.child_pid() or 'none'}")
        try:
            self.manager.stop()
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"⚠️ webapp stop raised, going on to the restart: {exc}")
            _wd_log(f"STOP webapp raised {type(exc).__name__}: {exc}; going on to start the replacement")

    def _capture_evidence(self, since: datetime.datetime, busy_for_s: float) -> Dict[str, Any]:
        """What the PC and the webapp look like now, for the forced restart's record."""
        cfg = load_webapp_config()
        secrets = log_window.configured_secrets(cfg)
        target = failure_evidence.Target(
            host=PROBE_HOST, port=self.manager.config.port, base_url=self.manager.base_url,
            pid=self.manager.child_pid(), exit_code=self.manager.child_exit_code(),
            session_host_port=cfg.session_host_port, known_host=KNOWN_HOST,
        )
        return failure_evidence.capture(
            target, since=since, busy_for_s=busy_for_s,
            redact=lambda text: log_window.redact(text, secrets))

    def _force_restart_webapp(self) -> Tuple[Optional[int], int]:
        """Stop the webapp process this tray launched, whatever state it is in, and
        start a fresh one. Only that pid and its children: a port held by any other
        process makes the start raise. Returns the pids stopped and started."""
        guard = self.respawn_guard
        previous = guard.pid
        if previous is not None and self.manager.child_pid() == previous:
            # The guard spares a child inside its startup window; this one has had its time.
            stop_process_tree(previous)
            deadline = time.monotonic() + STOPPED_WAIT_S
            # child_pid() polls the child: on POSIX an exited one reads as alive to the guard until then.
            # request-budget-exempt: a bounded wait (at most STOPPED_WAIT_S) inside one forced restart, never a background loop.
            while self.manager.child_pid() == previous and time.monotonic() < deadline:
                time.sleep(0.1)
        self._sync_requirements()
        if guard.respawn(self._spawn_webapp) is RespawnOutcome.STARTING:
            raise RuntimeError(f"webapp pid {previous} survived its stop")
        return previous, guard.pid

    def _on_session_host_down(self, failures: int) -> None:
        msg = (
            f"session-host on :{_session_host_port()} not listening "
            f"({failures} consecutive probes; detached, so its exit code is "
            f"unknown here, see {SESSION_HOST_LOG.name}) — self-heal will respawn it"
        )
        logger.error(f"❌ {msg}")
        _wd_log(f"DOWN {msg}")
        _notify("Session host down", msg)

    def _on_session_host_recover(self) -> None:
        self.session_host_healer.recovered()
        msg = f"session-host on :{_session_host_port()} listening again"
        logger.info(f"✅ {msg}")
        _wd_log(f"RECOVERED {msg}")

    def _heal_session_host(self, failures: int) -> None:
        """Watchdog ``on_failing``: respawn a session-host that is gone.
        :meth:`_start_session_host` re-checks the port and adopts instead
        when one came back in the meantime, so a live one is never doubled."""
        self.session_host_healer.attempt(f"{failures} probes found nothing listening")

    # -- Cloudflare tunnel lifecycle ------------------------------------------

    def _start_tunnel(self) -> None:
        if self.tunnel_hostname is None:
            return
        bin_path = shutil.which("cloudflared")
        if bin_path is None:
            logger.warning(
                "⚠️  cloudflared not on PATH — public URL won't be reachable. "
                "Install: winget install Cloudflare.cloudflared"
            )
            _notify(
                "Cloudflare tunnel",
                "cloudflared not on PATH — install via winget",
            )
            return
        cmd = [
            bin_path, "tunnel", "--config", str(TUNNEL_CONFIG_PATH), "run",
        ]
        kw: dict = dict(
            cwd=str(PROJECT_ROOT),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=NO_WINDOW_NEW_GROUP,
        )
        try:
            proc = subprocess.Popen(cmd, **kw)
        except OSError as exc:
            logger.warning(f"⚠️  cloudflared failed to launch: {exc}")
            _notify("Cloudflare tunnel", f"Failed to start: {exc}")
            return
        self.tunnel_proc = proc
        logger.info(
            f"🌍 Cloudflare tunnel started → https://{self.tunnel_hostname} "
            f"(pid={proc.pid})"
        )

        url = f"https://{self.tunnel_hostname}"
        token = (load_webapp_config().auth_token or "").strip()
        if token:
            url = append_auth_token(url, token)
        try:
            TUNNEL_URL_FILE.parent.mkdir(parents=True, exist_ok=True)
            TUNNEL_URL_FILE.write_text(url + "\n", encoding="utf-8")
        except OSError as exc:
            logger.warning(f"⚠️  Could not write {TUNNEL_URL_FILE}: {exc}")

    def _stop_tunnel(self) -> None:
        proc = self.tunnel_proc
        self.tunnel_proc = None
        if proc is None:
            return
        stop_child(proc, "cloudflared")
        try:
            if TUNNEL_URL_FILE.exists():
                TUNNEL_URL_FILE.unlink()
        except OSError:
            pass

    # -- menu actions ----------------------------------------------------

    def copy_local(self, icon, item) -> None:  # noqa: ARG002
        webapp_cfg = load_webapp_config()
        url = append_auth_token(self.manager.base_url, webapp_cfg.auth_token)
        if _clipboard_copy(url):
            _notify("Copied local URL", url)
        else:
            _notify("Local URL", url)

    def copy_tailscale(self, icon, item) -> None:  # noqa: ARG002
        host = tailscale.resolve_hostname(_ts_debug)
        if not host:
            reason = ""
            try:
                lines = TS_DEBUG_LOG.read_text(
                    encoding="utf-8"
                ).strip().splitlines()
                reason = lines[-1] if lines else ""
            except OSError:
                pass
            _notify(
                "Tailscale not available",
                reason
                or "Couldn't resolve a tailnet address — see webapp/tailscale_debug.log.",
            )
            return
        url = f"{self.manager.scheme}://{host}:{self.manager.config.port}"
        webapp_cfg = load_webapp_config()
        url = append_auth_token(url, webapp_cfg.auth_token)
        if _clipboard_copy(url):
            _notify("Copied Tailscale URL", url)
        else:
            _notify("Tailscale URL", url)

    def copy_tunnel(self, icon, item) -> None:  # noqa: ARG002
        if not TUNNEL_URL_FILE.exists():
            _notify(
                "No tunnel URL yet",
                "Run scripts/webapp_tunnel_named.bat to bring up the Cloudflare tunnel.",
            )
            return
        try:
            url = TUNNEL_URL_FILE.read_text(encoding="utf-8").strip()
        except OSError as exc:
            _notify("Tunnel URL read failed", str(exc))
            return
        if not url:
            _notify("Tunnel URL is empty", str(TUNNEL_URL_FILE))
            return
        if _clipboard_copy(url):
            _notify("Copied Cloudflare URL", url)
        else:
            _notify("Cloudflare URL", url)

    def restart_webapp(self, icon, item) -> None:  # noqa: ARG002
        def _do_restart():
            try:
                _notify("Launcher", "Restarting webapp…")
                self._start_webapp(restart=True)
                _notify("Launcher webapp restarted", self.manager.base_url)
            except Exception as exc:  # noqa: BLE001
                logger.error(f"❌ webapp restart failed: {exc}")
                _notify("Restart failed", str(exc))

        threading.Thread(target=_do_restart, daemon=True).start()

    def enroll_device(self, icon, item) -> None:  # noqa: ARG002
        """Open a one-time passkey enrollment window on the webapp.

        Opening it deliberately from the PC is what makes adding a new
        device to the terminal whitelist a conscious act.
        """
        def _do_enroll():
            url = (
                f"{self.manager.scheme}://127.0.0.1:{self.manager.config.port}"
                "/api/webauthn/enroll/window"
            )
            try:
                from src.clients._loopback_http import pooled_request

                # security-exempt: the URL is this launcher's own webapp on 127.0.0.1 and a port from its config, never a request value
                resp = pooled_request(
                    "POST", url, json={"seconds": 300}, timeout=5, verify=False
                )
                if resp.status_code == 200:
                    _notify(
                        "Passkey enrollment",
                        "5-minute window open — register your iPhone now "
                        "from the launcher's terminal screen.",
                    )
                else:
                    _notify(
                        "Passkey enrollment failed",
                        f"HTTP {resp.status_code}: {resp.text[:120]}",
                    )
            except Exception as exc:  # noqa: BLE001
                _notify("Passkey enrollment failed", str(exc))

        threading.Thread(target=_do_enroll, daemon=True).start()

    def show_status(self, icon, item) -> None:  # noqa: ARG002
        s = self.manager.status()
        # The one state that must not read as a quieter kind of "up":
        # a wedged uvicorn still holds the port, so the Status item says so in
        # its own title rather than letting `detail` scroll past as normal.
        if s.health in HEALTH_UNCONFIRMED:
            _notify("Launcher status — NOT answering", f"{s.detail} · {s.base_url}")
            return
        _notify("Launcher status", f"{s.detail} · {s.base_url}")

    def quit_app(self, icon, item) -> None:  # noqa: ARG002
        logger.info("👋 Tray quit requested")
        self.watchdog_stop.set()
        self._stop_tunnel()
        self.voice_connector.stop()
        self._stop_session_host()
        try:
            self.manager.stop()
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"⚠️  stop failed: {exc}")
        self.instance.release()
        icon.stop()

    def on_left_click(self, icon, item) -> None:  # noqa: ARG002
        webbrowser.open(self.manager.base_url)

    # -- run ---------------------------------------------------------------

    def run(self) -> int:
        """Start background threads, build the menu + icon, block until Quit."""
        import pystray  # type: ignore
        from pystray import Menu, MenuItem

        threading.Thread(target=self._start_session_host, daemon=True).start()
        threading.Thread(target=self._start, daemon=True).start()
        # Starts the voice connector when switched on, then follows Settings' switches;
        # the tray has no console, so every outcome, "off" included, goes to its log.
        threading.Thread(
            target=self.voice_connector.follow, args=(self.watchdog_stop,), daemon=True
        ).start()
        for watchdog in (self.watchdog, self.session_host_watchdog):
            threading.Thread(
                target=watchdog.run, args=(self.watchdog_stop,), daemon=True
            ).start()
        if self.tunnel_hostname is not None:
            threading.Thread(target=self._start_tunnel, daemon=True).start()

        menu = Menu(
            MenuItem("🚀 Open launcher", self.on_left_click, default=True),
            MenuItem("📋 Copy local URL", self.copy_local),
            MenuItem("📋 Copy Tailscale URL", self.copy_tailscale),
            MenuItem("📋 Copy Cloudflare URL", self.copy_tunnel),
            Menu.SEPARATOR,
            MenuItem("🔄 Restart webapp", self.restart_webapp),
            MenuItem("🔐 Enroll device (5 min)", self.enroll_device),
            MenuItem("ℹ️ Status", self.show_status),
            Menu.SEPARATOR,
            MenuItem("🚪 Quit", self.quit_app),
        )

        icon = pystray.Icon(
            "launcher",
            icon=_build_icon(),
            title="Launcher",
            menu=menu,
        )
        icon.run()
        if self.starter_exc is not None:
            return 1
        return 0


def run_tray(app_config: AppConfig) -> int:
    """Run the tray icon. Returns when the user picks Quit."""
    try:
        import pystray  # noqa: F401  (import-check only; TrayApp.run() re-imports)
    except ImportError as exc:
        logger.error(
            f"❌ pystray not installed ({exc}); install via `pip install -r requirements.txt`"
        )
        return 1

    # In-process single-instance guard: the tray.bat CIM
    # pre-check can let two near-simultaneous launches through, so the guarantee
    # must live in the process. Held for the tray's lifetime; the OS frees the
    # named mutex on exit.
    instance = SingleInstance(r"Global\app-launcher-tray")
    if not instance.acquired:
        logger.info("ℹ️  Another app-launcher tray is already running; exiting.")
        return 0

    return TrayApp(app_config, instance).run()

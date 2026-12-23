"""The tray's handle on the voice connector process.

Unlike the session-host, the connector holds no state worth keeping across a
restart, so it is an ordinary child of the tray: ``tray.bat --restart`` kills
it with the tray's subtree and the fresh tray starts it again. It runs only
while ``voice_connector.enabled`` is true; otherwise nothing listens on its
port and the tray log says the connector is off.

Settings › Security › Voice connector writes the switches into the config
block; :meth:`VoiceConnectorProcess.follow` re-reads it every
:data:`FOLLOW_INTERVAL_S` and stops or restarts the connector to match. Each
state change is written to :data:`supervisor_status.STATUS_FILE` for Settings.
"""

from __future__ import annotations

import logging
import subprocess
import sys
import threading
from pathlib import Path
from typing import Callable, Optional

from app.tray import registered_trays
from src import runtime_files
from src.subprocess_flags import NO_WINDOW
from src.voice_connector.standing import supervisor_status
from src.voice_connector.standing.config import VoiceConnectorConfig, parse
from src.webapp_config import load_webapp_config

logger = logging.getLogger(__name__)

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
# The connector's own stdout/stderr: the tray is windowless, so its logging
# has nowhere else to go. The call log is a separate file (src/voice_connector/guard/call_log.py).
PROCESS_LOG = PROJECT_ROOT / "webapp" / "voice-connector-process.log"
# How long a stopped connector gets to exit before it is killed: uvicorn
# answers a terminate within a second or two.
STOP_TIMEOUT_S = 5
# How often the tray re-reads the switches Settings writes. A switch turned
# off must stop the listener within 5 s: a 2 s beat plus uvicorn's ~1 s exit.
FOLLOW_INTERVAL_S = 2.0


def _load() -> VoiceConnectorConfig:
    return parse(load_webapp_config().voice_connector)


class VoiceConnectorProcess:
    """Starts the connector when switched on, and stops it on Quit."""

    def __init__(
        self,
        *,
        load: Callable[[], VoiceConnectorConfig] = _load,
        spawn: Callable[..., subprocess.Popen] = subprocess.Popen,
        port_listening: Callable[[int], bool] = registered_trays.port_listening,
        notify: Callable[[str], None] = logger.info,
        status_file: Optional[Path] = None,
    ) -> None:
        self._load = load
        self._spawn = spawn
        self._port_listening = port_listening
        self._notify = notify
        self._status_file = status_file or supervisor_status.STATUS_FILE
        self._child: Optional[subprocess.Popen] = None
        self._lock = threading.Lock()
        # The config the process was last started or stopped for.
        self._applied: Optional[VoiceConnectorConfig] = None
        self._state: Optional[str] = None

    def _report(self, state: str, msg: str, level: int = logging.INFO) -> str:
        """Log an outcome, hand it to ``notify`` (the tray's watchdog log, since
        the windowless tray's own log goes nowhere) and record the state."""
        self._state = state
        logger.log(level, msg)
        self._notify(msg)
        supervisor_status.write(state, msg, self._status_file)
        return msg

    def start(self, cfg: Optional[VoiceConnectorConfig] = None, cause: str = "tray start") -> str:
        """Start the connector if the config asks for it; return what happened."""
        if cfg is None:
            cfg = self._load()
            self._applied = cfg
        if not cfg.enabled:
            msg = f"voice connector off (voice_connector.enabled is not true); nothing started ({cause})"
            return self._report(supervisor_status.OFF, msg)
        problems = cfg.problems()
        if problems:
            msg = f"voice connector not started ({cause}): {'; '.join(problems)}"
            return self._report(supervisor_status.INVALID, msg, logging.ERROR)
        if self._port_listening(cfg.port):
            msg = (
                f"voice connector not started ({cause}): :{cfg.port} is already in use;"
                " it starts once the port is free"
            )
            return self._report(supervisor_status.WAITING_FOR_PORT, msg, logging.WARNING)
        cmd = [sys.executable, str(PROJECT_ROOT / "scripts" / "launcher.py"), "voice-connector"]
        with self._lock:
            try:
                runtime_files.make_dirs(PROCESS_LOG.parent)
                log_handle = runtime_files.open_for_write(
                    PROCESS_LOG, "a", encoding="utf-8", errors="replace"
                )
            except OSError as exc:
                msg = f"voice connector not started ({cause}): its log {PROCESS_LOG} cannot be opened ({exc})"
                return self._report(supervisor_status.LAUNCH_FAILED, msg, logging.ERROR)
            try:
                self._child = self._spawn(
                    cmd,
                    cwd=str(PROJECT_ROOT),
                    stdout=log_handle,
                    stderr=subprocess.STDOUT,
                    creationflags=NO_WINDOW,
                )
            except OSError as exc:
                msg = f"voice connector failed to launch ({cause}): {exc}"
                return self._report(supervisor_status.LAUNCH_FAILED, msg, logging.ERROR)
            finally:
                # The child holds its own handle; the tray's copy would pin the file.
                log_handle.close()
            pid = self._child.pid
        return self._report(supervisor_status.RUNNING, f"voice connector started on :{cfg.port} (pid {pid}, {cause})")

    def stop(self, cause: str = "tray quit") -> None:
        """Stop the child this tray started, if any."""
        with self._lock:
            child, self._child = self._child, None
        if child is None or child.poll() is not None:
            return
        self._report(supervisor_status.STOPPED, f"voice connector stopping (pid {child.pid}, {cause})")
        child.terminate()
        try:
            child.wait(timeout=STOP_TIMEOUT_S)
        except subprocess.TimeoutExpired:
            logger.warning(f"⚠️ voice connector pid {child.pid} ignored terminate; killing it")
            self._notify(f"voice connector pid {child.pid} ignored terminate; killed")
            child.kill()

    def running(self) -> bool:
        with self._lock:
            return self._child is not None and self._child.poll() is None

    def tick(self) -> Optional[str]:
        """Follow Settings' switches: when the config differs from the one last
        acted on, stop the connector and start it again as the new config
        says. Under an unchanged config, a start refused because the port was
        held (the child just stopped had not let go of it yet, or a restarted
        tray's predecessor had not) is retried on the first beat that finds the
        port free. Returns what happened, or ``None`` when nothing changed.

        A connector that exits on its own is reported once and not restarted,
        so a crash cannot become a restart loop; the next switch, or a tray
        restart, starts it again.
        """
        cfg = self._load()
        if cfg != self._applied:
            cause = "tray start" if self._applied is None else "switches changed"
            self._applied = cfg
            self.stop(cause)
            return self.start(cfg, cause)
        if self._state == supervisor_status.WAITING_FOR_PORT:
            if self._port_listening(cfg.port):
                return None
            return self.start(cfg, f":{cfg.port} came free after a refused start")
        if self._state == supervisor_status.RUNNING:
            with self._lock:
                child = self._child
            code = child.poll() if child is not None else None
            if code is not None:
                msg = (
                    f"voice connector exited on its own (pid {child.pid}, code {code});"
                    " not restarted until a switch changes or the tray restarts"
                )
                return self._report(supervisor_status.EXITED, msg, logging.WARNING)
        return None

    def follow(self, stop_event: threading.Event, interval_s: float = FOLLOW_INTERVAL_S) -> None:
        """The tray's loop: start (or report off) at once, then :meth:`tick`
        every ``interval_s`` until ``stop_event`` is set. One thread owns every
        start, so a boot start and a switch can never race. Each outcome
        reaches ``notify`` from where it happens."""
        while True:
            try:
                self.tick()
            except Exception as exc:  # noqa: BLE001 - the loop must outlive one bad read
                logger.warning(f"⚠️ voice connector: could not follow the switches: {exc}")
            if stop_event.wait(interval_s):
                return

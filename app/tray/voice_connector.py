"""The tray's handle on the voice connector process.

Unlike the session-host, the connector holds no state worth keeping across a
restart, so it is an ordinary child of the tray: ``tray.bat --restart`` kills
it with the tray's subtree and the fresh tray starts it again. It runs only
while ``voice_connector.enabled`` is true; otherwise nothing listens on its
port and the tray log says the connector is off.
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
from src.voice_connector.config import VoiceConnectorConfig, parse
from src.webapp_config import load_webapp_config

logger = logging.getLogger(__name__)

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
# The connector's own stdout/stderr: the tray is windowless, so its logging
# has nowhere else to go. The call log is a separate file (src/voice_connector/call_log.py).
PROCESS_LOG = PROJECT_ROOT / "webapp" / "voice-connector-process.log"
# How long a stopped connector gets to exit before it is killed: uvicorn
# answers a terminate within a second or two.
STOP_TIMEOUT_S = 5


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
    ) -> None:
        self._load = load
        self._spawn = spawn
        self._port_listening = port_listening
        self._child: Optional[subprocess.Popen] = None
        self._lock = threading.Lock()

    def start(self) -> str:
        """Start the connector if the config asks for it; return what happened."""
        cfg = self._load()
        if not cfg.enabled:
            msg = "voice connector off (voice_connector.enabled is not true); nothing started"
            logger.info(f"ℹ️ {msg}")
            return msg
        problems = cfg.problems()
        if problems:
            msg = f"voice connector not started: {'; '.join(problems)}"
            logger.error(f"❌ {msg}")
            return msg
        if self._port_listening(cfg.port):
            msg = f"voice connector not started: :{cfg.port} is already in use"
            logger.error(f"❌ {msg}")
            return msg
        cmd = [sys.executable, str(PROJECT_ROOT / "scripts" / "launcher.py"), "voice-connector"]
        with self._lock:
            try:
                runtime_files.make_dirs(PROCESS_LOG.parent)
                log_handle = runtime_files.open_for_write(
                    PROCESS_LOG, "a", encoding="utf-8", errors="replace"
                )
            except OSError as exc:
                msg = f"voice connector not started: its log {PROCESS_LOG} cannot be opened ({exc})"
                logger.error(f"❌ {msg}")
                return msg
            try:
                self._child = self._spawn(
                    cmd,
                    cwd=str(PROJECT_ROOT),
                    stdout=log_handle,
                    stderr=subprocess.STDOUT,
                    creationflags=NO_WINDOW,
                )
            except OSError as exc:
                msg = f"voice connector failed to launch: {exc}"
                logger.error(f"❌ {msg}")
                return msg
            finally:
                # The child holds its own handle; the tray's copy would pin the file.
                log_handle.close()
        msg = f"voice connector started on :{cfg.port} (pid {self._child.pid})"
        logger.info(f"🎙️ {msg}")
        return msg

    def stop(self) -> None:
        """Stop the child this tray started, if any."""
        with self._lock:
            child, self._child = self._child, None
        if child is None or child.poll() is not None:
            return
        logger.info(f"🛑 Stopping voice connector (pid {child.pid})")
        child.terminate()
        try:
            child.wait(timeout=STOP_TIMEOUT_S)
        except subprocess.TimeoutExpired:
            logger.warning(f"⚠️ voice connector pid {child.pid} ignored terminate; killing it")
            child.kill()

"""The isolation env a disposable webapp is spawned with: the e2e autoboot and the clean-tree smoke.

The disposable webapp mounts the usage log on ``runtime_db_path("app-launcher",
...)``, which falls back to the real ``C:\\sqlite\\app-launcher`` when no
override is set, so every gate run wrote its browser traffic into the file the
owner's own visits land in. Kept out of ``conftest.py`` so a non-browser test
can pin the env without importing the browser fixtures.
"""
from __future__ import annotations

from pathlib import Path

from src.clients.github import GH_CMD_ENV
from src.desktop.input import FAKE_INPUT_ENV
from src.fake_machine import FAKE_MACHINE_ENV
from src.life_os.google_calendar import TOKEN_ENV as CALENDAR_TOKEN_ENV
from src.package_sync import READ_ONLY_ENV as PACKAGE_SYNC_READ_ONLY_ENV
from src.runtime_data import app_dir_env_var
from tests.e2e.fixtures.env import (
    AUDIT_DIR_ENV,
    GUARD_FAKE_KEY,
    GUARD_FAKE_TASK,
    GUARD_KEY_ENV,
    GUARD_TASK_ENV,
    LID_ABSENT_ENV,
    SESSION_HOST_PORT_ENV,
    STARTUP_DIR_ENV,
    SYNTHETIC_GH_CMD,
    WEBAPP_CONFIG_PATH_ENV,
)
from tests.host._synthetic_host import synthetic_host_env

APP_SLUG = "app-launcher"


def runtime_data_env(runtime_data_dir: Path) -> dict[str, str]:
    """Env that points every ``src.runtime_data`` lookup at a per-run folder."""
    return {app_dir_env_var(APP_SLUG): str(runtime_data_dir)}


def webapp_isolation_env(
    *,
    session_host_port: int,
    config_path: Path,
    startup_dir: Path,
    audit_dir: Path,
    runtime_data_dir: Path,
    host_state_dir: Path,
) -> dict[str, str]:
    """Env that keeps a disposable webapp off the live session-host, files and accounts."""
    return {
        # Our session-host port and temp config, never the config's :8446 or the
        # real file (issues #260, #441). The port also marks the instance
        # non-canonical, so no machine-wide loop starts.
        SESSION_HOST_PORT_ENV: str(session_host_port),
        WEBAPP_CONFIG_PATH_ENV: str(config_path),
        STARTUP_DIR_ENV: str(startup_dir),
        GUARD_TASK_ENV: GUARD_FAKE_TASK,
        GUARD_KEY_ENV: GUARD_FAKE_KEY,
        LID_ABSENT_ENV: "1",
        AUDIT_DIR_ENV: str(audit_dir),
        **runtime_data_env(runtime_data_dir),
        # The Apps tab reads the perf ledger under the hooks state dir; a
        # disposable run must not show this machine's real results.
        "CLAUDE_HOOKS_STATE_DIR": str(host_state_dir),
        GH_CMD_ENV: SYNTHETIC_GH_CMD,
        # The Screen view's input is recorded, never sent: the run happens on
        # the owner's desktop (#1521).
        FAKE_INPUT_ENV: "1",
        # Listening ports and CPU load are invented, so two runs of one commit
        # show the same rows, not this machine's.
        FAKE_MACHINE_ENV: "1",
        # The pinned scan root lists a real checkout; a package sync write that
        # reaches the server must not move it.
        PACKAGE_SYNC_READ_ONLY_ENV: "1",
        # Settings asks Google about the Life OS calendar token: a disposable
        # run reads none, never the owner's.
        CALENDAR_TOKEN_ENV: str(host_state_dir / "no-google-token.json"),
        # The app renders under a synthetic account and home, so the
        # screenshot privacy check also catches the account name.
        **synthetic_host_env({}, host_state_dir),
    }

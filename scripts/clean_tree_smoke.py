"""The disposable start the clean-tree ratchet watches (``[clean_tree_ratchet]``).

Serves the webapp the way the tray does, on the port and scratch data dir the
ratchet picked, under the e2e gate's isolation env: its own config, state and
home folders, a session-host port nothing listens on (which also keeps every
machine-wide loop off), and no real GitHub or calendar. It never touches a
running instance, and the ratchet stops it once ``/healthz`` has answered::

    python scripts/clean_tree_smoke.py --port P --data-dir D
"""
from __future__ import annotations

import argparse
import json
import os
import secrets
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from app.webapp import serve  # noqa: E402
from app.webapp.event_loop import LOOP_FACTORY  # noqa: E402
from src.launching import agy_models  # noqa: E402
from tests._credential_hygiene import disposable_webapp_config  # noqa: E402
from tests.e2e._autoboot_env import webapp_isolation_env  # noqa: E402

CLOSED_PORT = 9  # no session-host listens here


def _no_agy_read() -> dict:
    """Stands in for the start-up read of the signed-in account's model list."""
    raise RuntimeError("not read by the clean-tree smoke")


def main() -> int:
    ap = argparse.ArgumentParser(description="Disposable webapp start for the clean-tree ratchet")
    ap.add_argument("--port", type=int, required=True)
    ap.add_argument("--data-dir", type=Path, required=True)
    args = ap.parse_args()

    data = args.data_dir
    state = data / "host-state"
    config_path = data / "webapp_config.json"
    # runtime-write-exempt: inside the ratchet's scratch folder, removed after the run
    state.mkdir(parents=True, exist_ok=True)
    config = disposable_webapp_config(secrets.token_urlsafe(24), state)
    # runtime-write-exempt: inside the ratchet's scratch folder, removed after the run
    config_path.write_text(json.dumps(config, indent=2), encoding="utf-8")
    os.environ.update(webapp_isolation_env(
        session_host_port=CLOSED_PORT,
        config_path=config_path,
        startup_dir=data / "startup",
        audit_dir=data / "audit",
        runtime_data_dir=data / "runtime",
        host_state_dir=state,
    ))
    # The CLI is found on the registry PATH, so no env var can hide it.
    agy_models._read = _no_agy_read
    return serve.main(["--host", "127.0.0.1", "--port", str(args.port), "--loop", LOOP_FACTORY])


if __name__ == "__main__":
    sys.exit(main())

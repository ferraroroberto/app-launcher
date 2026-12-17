"""Where the webapp listens: ``src/remote_bind.py`` (vendored) decides, this module feeds it this app's inputs.

The rule is the fleet's, in the vendored component: ``remote_access`` (on unless
``config.json``'s ``webapp`` section turns it off) with an app password and
access token stored binds every interface over HTTPS, using the certificate in
``webapp/certificates/`` when there is one (a tailnet leaf) and a self-signed
one it makes there otherwise; with no password it stays on loopback over HTTP.
What stays here is what only this app knows: the port, the password and token,
and the one line Settings shows.

Every launch path asks here (the tray's manager, ``python -m app.cli webapp``,
``scripts/webapp.bat``), so a change to the rule lands in all of them. The
server learns how it was started from :data:`BIND_STATE_ENV`, set by the
launcher: after a password is saved it cannot re-derive the state it started in.
"""

from __future__ import annotations

import argparse
import logging
import os
import sys
from pathlib import Path
from typing import Any, Mapping, Optional

from src import password
from src.remote_bind import CERT_DIR, REMOTE_STATES, Bind, hint
from src.remote_bind import resolve_bind as resolve_fleet_bind
from src.webapp_config import WebappConfig, load_webapp_config

logger = logging.getLogger(__name__)

# Set by whatever starts the server, read by the server for Settings and for
# whether a first password needs a restart.
BIND_STATE_ENV = "LAUNCHER_BIND_STATE"
# What Settings says when the server was not started through a launcher that
# set BIND_STATE_ENV: how it listens is not confirmed, which is not "this PC only".
STATE_UNKNOWN = "unknown"
UNKNOWN_HINT = "Not confirmed: this server was not started by the launcher, so how it listens is unknown."


def password_set(cfg: Optional[WebappConfig] = None) -> bool:
    """True when a sign-in password and the access token the page keeps after it are both stored.

    A config that could not be read counts as not set: the app stays on this PC
    rather than listening on a guess.
    """
    cfg = cfg or load_webapp_config()
    if cfg.load_error:
        logger.warning(f"⚠️ webapp_config could not be read, so remote access stays off: {cfg.load_error}")
        return False
    return bool(password.is_configured(legacy=cfg.auth_password) and (cfg.auth_token or "").strip())


def resolve_bind(port: int, remote_access: bool = True, cert_dir: Path = CERT_DIR) -> Bind:
    """The bind this app's port, switch and stored password give, made by the fleet rule."""
    return resolve_fleet_bind(
        port, remote_access=remote_access, password_set=password_set(), cert_dir=cert_dir
    )


def describe(state: Optional[str]) -> dict[str, Any]:
    """The Settings payload for a start-time state: ``state``, the one ``hint`` line, and whether other devices reach it."""
    if not state or state == STATE_UNKNOWN:
        return {"state": STATE_UNKNOWN, "hint": UNKNOWN_HINT, "remote": False}
    return {"state": state, "hint": hint(state), "remote": state in REMOTE_STATES}


def state_from_env(env: Optional[Mapping[str, str]] = None) -> Optional[str]:
    """The state the launcher recorded when it started this server, or None."""
    value = (env if env is not None else os.environ).get(BIND_STATE_ENV, "").strip()
    return value or None


def _configured() -> tuple[int, bool]:
    from app.webapp.manager import load_config  # noqa: PLC0415 - manager imports this module
    from src.app_config import load_app_config  # noqa: PLC0415

    config = load_config(load_app_config().webapp)
    return config.port, config.remote_access


def main(argv: Optional[list[str]] = None) -> int:
    """``serve-args`` prints the flags ``app.webapp.serve`` takes; ``state`` prints the state they were made for."""
    parser = argparse.ArgumentParser(prog="python -m app.webapp.bind", description="Print where the webapp listens.")
    parser.add_argument("command", choices=("serve-args", "state"))
    args = parser.parse_args(argv)
    port, remote = _configured()
    bind = resolve_bind(port, remote)
    logger.info(f"ℹ️ remote access: {bind.state} ({hint(bind.state)})")
    if args.command == "state":
        sys.stdout.write(bind.state + "\n")
    else:
        sys.stdout.write(" ".join(f'"{a}"' if " " in a else a for a in bind.serve_args()) + "\n")
    return 0


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(message)s", stream=sys.stderr)
    sys.exit(main())

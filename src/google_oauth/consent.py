"""The one-time browser consent that mints an app's token.

    python -m src.google_oauth --token <path> --scope calendar.events

Run by the owner, once per app. It opens Google's consent page in a browser,
against the shared client, and saves a token that refreshes itself afterwards.
"""

from __future__ import annotations

import argparse
import logging
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from .errors import GoogleLibrariesMissingError, google_module
from .scopes import SCOPE_NAMES, missing_scopes
from .shared_client import SharedClientError, require_shared_client
from .token_store import write_atomically

logger = logging.getLogger(__name__)

FlowLoader = Callable[[str, list[str]], Any]


class ConsentError(RuntimeError):
    """The consent finished without a token this app can use."""


def authorize(
    token_path: Path,
    scopes: Sequence[str],
    *,
    port: int = 0,
    open_browser: bool = True,
    flow_loader: FlowLoader | None = None,
) -> None:
    """Run the consent and save the token; nothing is saved unless every scope was granted.

    Google lets a person untick a scope on the consent page. A token saved
    without it would look connected and then fail at the first call that needs it.
    """
    if not scopes:
        raise ConsentError("no scope was asked for")
    client = require_shared_client()
    if flow_loader is None:
        flow_loader = google_module("google_auth_oauthlib.flow").InstalledAppFlow.from_client_secrets_file
    flow = flow_loader(str(client), list(scopes))
    try:
        credentials = flow.run_local_server(
            host="127.0.0.1", port=port, access_type="offline", prompt="consent", open_browser=open_browser
        )
    except Warning:
        # oauthlib raises a Warning when the granted scopes differ from those asked for.
        raise ConsentError("the consent did not grant exactly the scopes asked for; run it again") from None
    if not credentials.refresh_token:
        raise ConsentError("Google returned no refresh token; remove the app's old access and run it again")
    granted = getattr(credentials, "granted_scopes", None)
    absent = missing_scopes(granted if granted is not None else credentials.scopes or (), scopes)
    if absent:
        raise ConsentError(f"the consent did not grant {', '.join(absent)}; run it again and tick every box")
    write_atomically(token_path, credentials.to_json())


def main(argv: list[str] | None = None) -> int:
    """The consent command."""
    parser = argparse.ArgumentParser(description="Run the Google consent once for this app.")
    parser.add_argument("--token", required=True, type=Path, help="this app's own git-ignored token file")
    parser.add_argument("--scope", required=True, action="append", choices=sorted(SCOPE_NAMES), help="repeatable")
    parser.add_argument("--port", default=0, type=int)
    parser.add_argument("--no-browser", action="store_true")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    logger.info("ℹ️ Opening Google consent for: %s", ", ".join(args.scope))
    try:
        authorize(
            args.token,
            [SCOPE_NAMES[name] for name in args.scope],
            port=args.port,
            open_browser=not args.no_browser,
        )
    except (ConsentError, GoogleLibrariesMissingError, SharedClientError) as exc:
        logger.error("❌ %s", exc)
        return 1
    logger.info("✅ Token saved at %s. Never copy it to another app.", args.token)
    return 0

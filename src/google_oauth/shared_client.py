"""Where the fleet's one OAuth client file lives on this machine.

``<fleet config folder>/google/oauth_client.json``, in the folder
``fleet_root.fleet_config_path`` already names (``$XDG_CONFIG_HOME/fleet``, else
``~/.config/fleet``). It is a fact about the machine, so it sits in the user's
home and never in a checkout. ``FLEET_GOOGLE_OAUTH_CLIENT`` names another file.

A path inside a git checkout is refused: one ``git add`` away from publishing
the secret is too close, whatever ``.gitignore`` says.
"""

from __future__ import annotations

import os
from pathlib import Path

from ..fleet_root import fleet_config_path

CLIENT_ENV = "FLEET_GOOGLE_OAUTH_CLIENT"


class SharedClientError(RuntimeError):
    """The shared client file is absent, or somewhere it must never be."""


def shared_client_path() -> Path:
    """The shared OAuth client file's path; the file itself may not exist yet."""
    override = os.environ.get(CLIENT_ENV, "").strip()
    path = Path(override).expanduser() if override else fleet_config_path().parent / "google" / "oauth_client.json"
    if not path.is_absolute():
        raise SharedClientError(f"the shared Google client path is not absolute: {path}")
    for folder in path.resolve().parents:
        if (folder / ".git").exists():
            raise SharedClientError(f"the shared Google client must live outside every repo, not in {folder}")
    return path


def require_shared_client() -> Path:
    """The shared client file, or an error naming where to put it."""
    path = shared_client_path()
    if not path.is_file():
        raise SharedClientError(f"no shared Google client file at {path}; see docs/google-oauth.md")
    return path

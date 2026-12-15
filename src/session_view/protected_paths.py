"""What a session file is never opened from, wherever it sits.

The owner's "open files anywhere" setting (``outbox_allow_any_local_path``)
lets every reader of the outbox's roots open any file on a local drive; this
fixed list stays closed under it. It is judged on the **resolved** path, so a
link, a short (8.3) name, a stream suffix or a trailing dot is the file it
names. app-launcher-lite keeps a counterpart rule.

It goes by names, by where a file sits and, for a browser profile, by the
files a profile holds, so a secret kept under another name is not recognised.
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Dict, Iterable, Optional, Tuple

from src.audit import PROJECT_ROOT
from src.webapp_settings.values import WEBAPP_CONFIG_PATH_ENV

ENV_MESSAGE = "environment (.env) files are never opened"
SSH_CLOUD_MESSAGE = "SSH keys and cloud credential folders are never opened"
BROWSER_MESSAGE = "browser profiles are never opened"
STORE_MESSAGE = "credential stores and key files are never opened"
OWN_MESSAGE = "this app’s own secrets and settings are never opened"

# A "credentials" name is a secret only as a data file: source code that
# handles credentials stays readable.
CREDENTIAL_SUFFIXES = ("", ".csv", ".ini", ".json", ".toml", ".txt", ".xml", ".yaml", ".yml")

# This app's secret files by name, backups and lock files included, so another
# checkout's copy stays closed too.
_OWN_NAME_RE = re.compile(r"(webapp_config|app_password|web_push|webauthn_devices)\.json(\..*)?")

# Folder runs are consecutive path parts, matched anywhere in a path.
_SSH_CLOUD_RUNS: Tuple[Tuple[str, ...], ...] = (
    (".ssh",), (".aws",), (".azure",), (".gnupg",), (".kube",), (".docker",), (".oci",),
    (".config", "gcloud"), ("roaming", "gcloud"),
)
_SSH_KEY_PREFIXES = ("id_rsa", "id_dsa", "id_ecdsa", "id_ed25519")

_BROWSER_RUNS: Tuple[Tuple[str, ...], ...] = (
    ("google", "chrome"), ("google", "chrome beta"), ("google", "chrome dev"), ("google", "chrome sxs"),
    ("microsoft", "edge"), ("microsoft", "edge beta"), ("microsoft", "edge dev"), ("microsoft", "edge sxs"),
    ("bravesoftware",), ("chromium", "user data"), ("vivaldi", "user data"), ("opera software",),
    ("mozilla", "firefox"), (".mozilla",), ("thunderbird", "profiles"),
    (".config", "google-chrome"), (".config", "chromium"),
    ("application support", "chromium"), ("application support", "firefox"), ("library", "cookies"),
)
# A profile file by name, wherever it was copied to.
_PROFILE_FILE_NAMES = frozenset({
    "login data", "login data for account", "cookies", "web data", "local state",
    "key4.db", "logins.json", "cookies.sqlite",
})
# Any folder holding one of these is a browser profile, whatever it is called
# (an automation run's own profile folder).
_PROFILE_MARKERS = ("Local State", "Login Data", "key4.db", "cookies.sqlite")

_STORE_RUNS: Tuple[Tuple[str, ...], ...] = (
    ("glab-cli",), (".config", "gh"), ("roaming", "github cli"),
    ("microsoft", "credentials"), ("microsoft", "protect"), ("microsoft", "vault"),
    ("system32", "config"), ("library", "keychains"),
)
# Copilot CLI's sign-in and server settings, in whichever folder is its home.
# The rest of that folder (a session's own files) stays openable.
_COPILOT_SECRETS = ("config.json", "mcp-config.json", "mcp-oauth-config")
_STORE_NAMES = frozenset({".netrc", "_netrc", ".git-credentials", ".npmrc", ".pypirc"})
_STORE_SUFFIXES = (
    ".key", ".pem", ".pfx", ".p12", ".ppk", ".kdbx", ".kdb", ".jks", ".keystore", ".keychain", ".keychain-db",
)


def is_secret_name(name: str) -> bool:
    """Is ``name`` a secret-bearing file's: ``.env*``, ``*.key``, ``*.pem``,
    or a credentials file?"""
    low = name.lower()
    stem, suffix = os.path.splitext(low)
    return (
        low.startswith(".env")
        or suffix in (".key", ".pem")
        or ("credentials" in stem and suffix in CREDENTIAL_SUFFIXES)
    )


def _has_run(parts: Tuple[str, ...], runs: Tuple[Tuple[str, ...], ...]) -> bool:
    return any(parts[i:i + len(run)] == run for run in runs for i in range(len(parts)))


def _is_own(resolved: Path, keep_closed: Iterable[str]) -> bool:
    """This app's secrets: its config folder (the committed samples aside), a
    config file moved elsewhere, its TLS keys, its secret files by name, and
    each path in ``keep_closed``."""
    name = resolved.name.lower()
    if _OWN_NAME_RE.fullmatch(name):
        return True
    root = PROJECT_ROOT.resolve()
    if resolved.is_relative_to(root / "config") and not name.endswith(".sample.json"):
        return True
    closed = [str(root / "webapp" / "certificates"), os.environ.get(WEBAPP_CONFIG_PATH_ENV, ""), *keep_closed]
    for raw in closed:
        text = os.path.expandvars(os.path.expanduser(str(raw or "").strip()))
        # A network path cannot hold a local file, and resolving one opens a connection.
        if not text or text.replace("/", "\\").startswith("\\\\") or not os.path.isabs(text):
            continue
        if resolved.is_relative_to(os.path.realpath(text)):
            return True
    return False


def _copilot_home() -> Path:
    """Copilot CLI's home folder: ``COPILOT_HOME`` when set, else its default
    under the user's home."""
    raw = os.environ.get("COPILOT_HOME", "").strip()
    return Path(os.path.expanduser(raw)) if raw else Path.home() / ".copilot"


def _is_copilot_secret(resolved: Path) -> bool:
    home = Path(os.path.realpath(_copilot_home()))
    return any(resolved.is_relative_to(home / name) for name in _COPILOT_SECRETS)


def _in_profile(resolved: Path, seen: Dict[Path, bool]) -> bool:
    """Is ``resolved``, or a folder above it, one holding a profile's files?"""
    for folder in (resolved, *resolved.parents):
        if folder not in seen:
            seen[folder] = any(os.path.isfile(folder / marker) for marker in _PROFILE_MARKERS)
        if seen[folder]:
            return True
    return False


def never_opened(resolved: Path, keep_closed: Iterable[str], seen: Dict[Path, bool]) -> Optional[str]:
    """Why ``resolved`` is never opened, or None. ``keep_closed`` adds paths
    the settings name as secrets; ``seen`` remembers which folders are browser
    profiles, for one request."""
    name = resolved.name.lower()
    parts = tuple(part.lower() for part in resolved.parts)
    if _is_own(resolved, keep_closed):
        return OWN_MESSAGE
    if name.startswith(".env") or name.endswith(".env"):
        return ENV_MESSAGE
    if _has_run(parts, _SSH_CLOUD_RUNS) or name.startswith(_SSH_KEY_PREFIXES):
        return SSH_CLOUD_MESSAGE
    if (
        _has_run(parts, _BROWSER_RUNS)
        or (name in _PROFILE_FILE_NAMES and resolved.is_file())
        or _in_profile(resolved, seen)
    ):
        return BROWSER_MESSAGE
    if (
        _has_run(parts, _STORE_RUNS)
        or name in _STORE_NAMES
        or name.endswith(_STORE_SUFFIXES)
        or is_secret_name(name)
        or _is_copilot_secret(resolved)
    ):
        return STORE_MESSAGE
    return None

"""One app's token file, and the note of when it last worked.

The token path is always the caller's: each app keeps its own token in its own
git-ignored place. The note beside it holds one timestamp and nothing secret.
"""

from __future__ import annotations

import json
import logging
import os
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .errors import MissingTokenError, TokenUnreadableError

logger = logging.getLogger(__name__)

# Windows refuses to replace a file another process holds open; a reader is done
# within milliseconds.
_REPLACE_ATTEMPTS = 5
_REPLACE_PAUSE_S = 0.05
# A last-use time is read by a person, so one write a minute is exact enough and
# a paged read does not rewrite the note on every request.
_USE_INTERVAL_S = 60.0


def write_atomically(path: Path, text: str) -> None:
    """Replace ``path`` with ``text`` so a reader sees the old file or the new one, never half.

    Each writer gets its own temporary file (owner-only where the platform has
    modes), so two processes refreshing at once cannot mix their bytes.
    """
    # runtime-write-exempt: caller-supplied token path, outside the code tree by contract
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, name = tempfile.mkstemp(prefix=path.name, suffix=".tmp", dir=path.parent)
    temporary = Path(name)
    try:
        # runtime-write-exempt: caller-supplied token path, outside the code tree by contract
        with os.fdopen(handle, "w", encoding="utf-8") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        for attempt in range(1, _REPLACE_ATTEMPTS + 1):
            try:
                os.replace(temporary, path)
                return
            except PermissionError:
                if attempt == _REPLACE_ATTEMPTS:
                    raise
                time.sleep(_REPLACE_PAUSE_S)
    finally:
        temporary.unlink(missing_ok=True)


def read_token(path: Path) -> dict[str, Any]:
    """The token file as a dict; absent and unreadable are different errors.

    Only a file confirmed absent is "missing": a permission or disk error says
    nothing about whether a token exists. Nothing is chained, because a JSON
    error carries the whole document, which here is the token.
    """
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise MissingTokenError("no Google token yet; run the app's consent") from None
    except OSError as exc:
        raise TokenUnreadableError(f"the Google token file could not be read ({type(exc).__name__})") from None
    except ValueError:
        raise TokenUnreadableError("the Google token file is not valid JSON") from None
    if not isinstance(data, dict):
        raise TokenUnreadableError("the Google token file is not a token")
    return data


def token_scopes(data: dict[str, Any]) -> tuple[str, ...]:
    """The scopes recorded in a token (a list, or one space-separated string)."""
    raw = data.get("scopes")
    if isinstance(raw, str):
        return tuple(raw.split())
    if isinstance(raw, list) and all(isinstance(scope, str) for scope in raw):
        return tuple(raw)
    raise TokenUnreadableError("the Google token file does not say which scopes it was granted")


def last_use_path(token_path: Path) -> Path:
    """The note holding this token's last successful use."""
    return token_path.with_name(token_path.name + ".last-use.json")


def read_last_use(token_path: Path) -> datetime | None:
    """When an API call last succeeded with this token, or ``None`` if that is not known."""
    try:
        note = json.loads(last_use_path(token_path).read_text(encoding="utf-8"))
        moment = datetime.fromisoformat(note["last_success"])
    except FileNotFoundError:
        return None
    except (OSError, ValueError, KeyError, TypeError) as exc:
        logger.warning("⚠️ Google last-use note could not be read (%s)", type(exc).__name__)
        return None
    return moment if moment.tzinfo is not None else None


class UseRecorder:
    """Notes that a token just worked; a note that cannot be written never fails the call."""

    def __init__(self, token_path: Path) -> None:
        self._token_path = token_path
        self._written_at: float | None = None

    def __call__(self) -> None:
        now = time.monotonic()
        if self._written_at is not None and now - self._written_at < _USE_INTERVAL_S:
            return
        stamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
        try:
            write_atomically(last_use_path(self._token_path), json.dumps({"last_success": stamp}))
        except OSError as exc:
            logger.warning("⚠️ Google last-use note could not be written (%s)", type(exc).__name__)
            return
        self._written_at = now

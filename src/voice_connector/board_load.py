"""A voice read of the Board that waits for a cold cache instead of answering unknown.

After a webapp restart the GitHub cache and the owner-check list are empty
until a Board view starts the refresh (``src/board/view_refresh.py``). A spoken
read has no Board open, so it asks for the same view (``GET /api/board?view=1``,
which keeps the server's single flight, once-per-TTL and rate-limit back-off)
and waits a short, bounded time for the section it needs to land.
"""

from __future__ import annotations

import time
from typing import Any, Callable, Dict, NamedTuple, Optional

from src.voice_connector.answers import read
from src.voice_connector.launcher import Fetch

BOARD = "/api/board"

#: Inside the launcher client's 10 s read timeout and a voice call's patience.
WAIT_SECONDS = 6.0
POLL_SECONDS = 0.5

READY = "ready"
LOADING = "loading"
FAILED = "failed"

LOADING_MESSAGE = "The Board is still loading from GitHub. Ask again in a few seconds."


def _now() -> float:
    return time.monotonic()


def _pause(seconds: float) -> None:
    time.sleep(seconds)


class BoardRead(NamedTuple):
    """The board body, and whether the section asked for was ``ready``, still
    ``loading`` at the bound, or ``failed`` (with the refresh's error)."""

    board: Dict[str, Any]
    state: str
    error: Optional[str]


def read_board(
    fetch: Fetch,
    section: str,
    *,
    wait_seconds: float = WAIT_SECONDS,
    poll_seconds: float = POLL_SECONDS,
    clock: Optional[Callable[[], float]] = None,
    sleep: Optional[Callable[[float], None]] = None,
) -> BoardRead:
    """Read the Board as a view; wait up to ``wait_seconds`` for ``section``
    (``"github"`` or ``"owner_checks"``) to be filled.

    A section already filled answers at once, even when it is older than the
    TTL: the view has started its refresh, and old data beats a wait. A
    section the body does not carry counts as not filled.
    """
    clock = clock or _now
    sleep = sleep or _pause
    deadline = clock() + wait_seconds
    while True:  # request-budget-exempt: a bounded wait (at most wait_seconds) inside one voice read, never a background loop.
        board = read(fetch, BOARD, {"view": "1"})
        part = board.get(section) or {}
        if part.get("available"):
            return BoardRead(board, READY, None)
        if clock() >= deadline:
            error = part.get("error")
            return BoardRead(board, FAILED if error else LOADING, str(error) if error else None)
        sleep(poll_seconds)


def not_ready_message(result: BoardRead, what: str) -> str:
    """What to say for a section that is not ready: loading is not unknown."""
    if result.state == FAILED:
        return f"The refresh of {what} failed ({result.error}), so it is not known."
    return LOADING_MESSAGE

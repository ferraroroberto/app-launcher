"""The two bounded waits of a package sync run: for a quieter computer, and for a repo's sessions to end.

Neither wait ever forces anything. A computer whose load cannot be read is not a quiet one, and
a repo still busy when the wait ends goes through the normal preflight, which skips it.
"""

from __future__ import annotations

import time
from typing import Any, Callable, Dict, Iterator, List, Optional, Sequence, Tuple

from src import system_load
from src.package_sync import preflight
from src.package_sync.repos import PinnedRepo

#: Longest wait for the load to fall before an unknown gate is left unretried.
QUIET_WAIT_S = 600
QUIET_POLL_S = 10
#: Longest stretch in which no waiting repo becomes idle; past it the rest are skipped as busy.
IDLE_WAIT_S = 600
IDLE_POLL_S = 5

#: A row to move and its target; None targets the latest release.
Item = Tuple[PinnedRepo, Optional[str]]


def until_quiet(level: Callable[[], str] = system_load.trend_level, sleep: Callable[[float], None] = time.sleep) -> str:
    """Wait until the computer is not busy; empty when it is quiet, else why it was not seen to be."""
    waited = 0
    while (now := level()) != system_load.LEVEL_NORMAL:
        if waited >= QUIET_WAIT_S:
            return ("the computer's load could not be read" if now == system_load.LEVEL_UNKNOWN
                    else "the computer stayed busy")
        sleep(QUIET_POLL_S)
        waited += QUIET_POLL_S
    return ""


def as_they_go_idle(
    items: Sequence[Item],
    sessions: Callable[[], Optional[List[Dict[str, Any]]]],
    waiting: Callable[[Item], None],
    sleep: Callable[[float], None] = time.sleep,
) -> Iterator[Item]:
    """Each item once no session in its repo is mid-turn, in order where several are ready.

    ``waiting`` is told the first item held back each time none is ready.
    """
    left, waited = list(items), 0
    while left:
        live = sessions()
        ready = next((i for i in left if preflight.busy(i[0].path, live) is None), None)
        if ready is None and waited < IDLE_WAIT_S:
            waiting(left[0])
            sleep(IDLE_POLL_S)
            waited += IDLE_POLL_S
            continue
        if ready is None:
            yield from left
            return
        left.remove(ready)
        waited = 0
        yield ready

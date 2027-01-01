"""The progress of a long run a person is watching.

Sync all and the History refresh both take long enough on a phone that a bare
hourglass reads as stuck. A run records how many items are done, the one most
recently started and a result per item, so the page can count along and then
report. Both screens read the same shape (``started_at``, ``finished_at``,
``total``, ``done``, ``current``, ``error``, ``results``).

It lives in memory only: it describes the run in flight (or the last one), not
anything worth saving. Workers write from their own threads, a reader gets a copy.
"""

from __future__ import annotations

import threading
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, Optional


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def idle_snapshot() -> Dict[str, Any]:
    """The shape a screen reads before the first run of this process."""
    return {
        "started_at": None, "finished_at": None, "total": 0, "done": 0,
        "current": None, "error": None, "results": [],
    }


class RunProgress:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._state: Optional[Dict[str, Any]] = None

    def begin(
        self,
        total: int,
        *,
        started_at: Optional[str] = None,
        results: Iterable[Dict[str, Any]] = (),
        error: Optional[str] = None,
        items: Optional[Iterable[Dict[str, Any]]] = None,
    ) -> None:
        """Start a run over ``total`` items, replacing the last one.

        ``results`` are items settled before the run began (a skip): they are
        listed from the first moment and not counted in ``done``. ``items``, when
        given, names what the run walks; the snapshot has the key only then.
        """
        with self._lock:
            self._state = {
                "started_at": started_at or _now(),
                "finished_at": None,
                "total": total,
                "done": 0,
                "current": None,
                "error": error,
                "results": [dict(r) for r in results],
            }
            if items is not None:
                self._state["items"] = [dict(i) for i in items]

    def started(self, name: str, step: str = "") -> None:
        """A worker picked ``name`` up: it is the item shown while it runs.

        ``step`` says what it is doing; the snapshot has a ``step`` only while there is one, with
        ``step_at``, when it began. Saying the same step of the same item again keeps that time.
        """
        with self._lock:
            if self._state is not None:
                same = (self._state["current"], self._state.get("step")) == (name, step)
                since = self._state.get("step_at") if same else None
                self._state["current"] = name
                self._state.pop("step", None)
                self._state.pop("step_at", None)
                if step:
                    self._state.update(step=step, step_at=since or _now())

    def record(self, result: Dict[str, Any]) -> None:
        """An item finished, with its outcome."""
        with self._lock:
            if self._state is not None:
                self._state["results"].append(dict(result))
                self._state["done"] += 1

    def finish(self, error: Optional[str] = None, *, finished_at: Optional[str] = None) -> None:
        """End the run; without ``error``, one set at :meth:`begin` stays."""
        with self._lock:
            if self._state is not None:
                self._state["finished_at"] = finished_at or _now()
                self._state["current"] = None
                self._state.pop("step", None)
                self._state.pop("step_at", None)
                if error is not None:
                    self._state["error"] = error

    def snapshot(self) -> Optional[Dict[str, Any]]:
        with self._lock:
            if self._state is None:
                return None
            return {**self._state, "results": [dict(r) for r in self._state["results"]]}

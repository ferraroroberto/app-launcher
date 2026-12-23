"""A schedule-coverage answer with nothing missed, for tests that decorate job rows."""

from __future__ import annotations

from unittest.mock import MagicMock


def coverage_ok() -> MagicMock:
    return MagicMock(return_value={
        "state": "ok", "detail": "", "problems": [], "missing_tasks": [], "disabled_tasks": [],
        "missed_count": 0, "missed_fires": [],
    })

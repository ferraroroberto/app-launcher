"""The hot polls' wall-clock deadline, off for every ``webapp_client`` test.

``tests/conftest.py`` imports both fixtures. Past the real deadline a polled
route answers with its last good payload, so a test that reads one again after
a change gets the old answer whenever the box is loaded.
"""

from __future__ import annotations

import pytest


@pytest.fixture
def _no_hot_poll_deadline(monkeypatch) -> float:
    """Switch the deadline off and return the real one."""
    from app.webapp import hot_poll

    real = hot_poll.DEADLINE_S
    monkeypatch.setattr(hot_poll, "DEADLINE_S", float("inf"))
    return real


@pytest.fixture
def real_hot_poll_deadline(webapp_client, _no_hot_poll_deadline, monkeypatch) -> None:
    """For a test of the stale answer a ``webapp_client`` poll gives past its deadline."""
    from app.webapp import hot_poll

    monkeypatch.setattr(hot_poll, "DEADLINE_S", _no_hot_poll_deadline)

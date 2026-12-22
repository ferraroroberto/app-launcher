"""Shared by the chief's unit tests."""

from __future__ import annotations

import pytest

from app.webapp.routers import misc


@pytest.fixture(autouse=True)
def host_build(monkeypatch):
    """The session-host's build as a lost ring logs it; no test reads a real host."""
    facts = {"git_sha": "abc1234", "freshness": "fresh"}
    monkeypatch.setattr(misc, "session_host_against_webapp", lambda port: facts, raising=False)
    return facts

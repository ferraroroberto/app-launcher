"""Fixtures the voice connector's unit tests share."""

from __future__ import annotations

import pytest

from src.voice_connector import board_load


@pytest.fixture
def clock(monkeypatch):
    """Time that only the connector's own waits move."""
    now = [0.0]
    monkeypatch.setattr(board_load, "_now", lambda: now[0])
    monkeypatch.setattr(board_load, "_pause", lambda s: now.__setitem__(0, now[0] + s))
    return now



"""Fixtures for the Board drill-down tests: the passkey gate bypassed."""

from __future__ import annotations

import pytest

from tests._pc_trust import treat_testclient_as_pc


@pytest.fixture
def _bypass_gate(monkeypatch):
    """Treat the TestClient host as loopback so the gated proxy logic is
    exercised (the gate itself is covered by TestGateRefusal)."""
    treat_testclient_as_pc(monkeypatch)

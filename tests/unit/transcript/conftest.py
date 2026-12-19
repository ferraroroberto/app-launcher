"""The transcript endpoints skip the passkey gate when a test asks for _bypass_gate."""

from __future__ import annotations

import pytest

from tests._pc_trust import treat_testclient_as_pc


@pytest.fixture
def _bypass_gate(monkeypatch):
    treat_testclient_as_pc(monkeypatch)

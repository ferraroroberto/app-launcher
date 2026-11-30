"""Fixtures shared across the unit suite's directories."""

from __future__ import annotations

import logging
from typing import Callable

import pytest

_SCAN_LOGGER = "src.ports_scan"


@pytest.fixture
def scan_reason(caplog: pytest.LogCaptureFixture) -> Callable[[], str]:
    """``scan_reason()`` is what the listener scan logged in this test, for an assertion message.

    A scan that cannot be read shows up further on as a ``None`` or a refusal, and a machine only
    the nightly reaches leaves nothing but the failure message, so the reason has to be in it.
    """
    caplog.set_level(logging.INFO, logger=_SCAN_LOGGER)

    def _logged() -> str:
        lines = [r.getMessage() for r in caplog.records if r.name == _SCAN_LOGGER]
        return "\n".join(dict.fromkeys(lines)) or "the listener scan logged no unknown"

    return _logged

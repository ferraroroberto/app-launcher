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


@pytest.fixture(autouse=True)
def _no_job_event_lines_in_the_real_log(monkeypatch: pytest.MonkeyPatch) -> None:
    """A test's failing throwaway Job must not write into this checkout's ``chief-doorbell.log``.

    The executor attaches the file handler itself, and one attached by an earlier test's
    ``create_app()`` would still sit on these module loggers, so both are taken away here.
    """
    from app.webapp import observability  # noqa: PLC0415 - only the unit suite needs the swap

    monkeypatch.setattr(observability, "ensure_job_event_log_handler", lambda: None)
    monkeypatch.setattr(observability, "ensure_job_runner_log_handler", lambda target: None)
    for name in ("src.chief.events.job_failed", "src.chief.events.job_silent", "launcher.jobexit"):
        monkeypatch.setattr(logging.getLogger(name), "handlers", [])


@pytest.fixture(autouse=True)
def _no_stored_password_for_the_bind(monkeypatch: pytest.MonkeyPatch) -> None:
    """The bind rule reads the stored password and access token; a unit test must not read this PC's.

    With a password set, ``resolve_bind`` makes a self-signed certificate in ``webapp/certificates/``,
    which a worktree shares with the primary checkout. A test that wants one stores its own.
    """
    from app.webapp import bind  # noqa: PLC0415 - only the unit suite needs the swap
    from src.webapp_config import WebappConfig  # noqa: PLC0415

    monkeypatch.setattr(bind, "load_webapp_config", lambda: WebappConfig())

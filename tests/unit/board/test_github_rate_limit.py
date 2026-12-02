"""GitHub's secondary rate limit: a short message, a longer wait, spaced searches.

``gh`` is stubbed with the line it prints for such a 403; clocks and sleeps are
injected, so nothing here waits on real time.
"""

from __future__ import annotations

import logging
import re
import subprocess
import types

import pytest

from src.board import view_refresh
from src.clients import github as github_client

OWNER = "demo-owner"
TTL = view_refresh.REFRESH_TTL_SECONDS
# One line, as `gh search` prints it; `gh` shows no Retry-After header.
SECONDARY = (
    "HTTP 403: You have exceeded a secondary rate limit. Please include the request ID "
    "`ABCD:12:34` and timestamp `2026-01-01 00:00:00 UTC`. (https://api.github.com/search/issues?q=x)"
)
SLOW_DOWN = r"GitHub asked us to slow down; next read at \d\d:\d\d"


class _Clock:
    def __init__(self) -> None:
        self.now = 1000.0
        self.slept: list = []

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.now += seconds


@pytest.fixture
def clock(monkeypatch) -> _Clock:
    fake = _Clock()
    monkeypatch.setattr(github_client, "monotonic", fake, raising=False)
    monkeypatch.setattr(github_client, "sleep", fake.sleep, raising=False)
    monkeypatch.delenv(github_client.GH_CMD_ENV, raising=False)
    github_client.reset_cache()
    return fake


def _gh(monkeypatch, stderr_for=lambda argv: "") -> list:
    """Stub ``gh``: a call whose ``stderr_for`` is non-empty exits 1 with it."""
    calls: list = []

    def run(argv, **_kwargs):
        calls.append(argv)
        err = stderr_for(argv)
        return subprocess.CompletedProcess(argv, 1 if err else 0, stdout="" if err else "[]", stderr=err)

    monkeypatch.setattr(github_client.subprocess, "run", run)
    return calls


def _gate(clock: _Clock):
    """``poll(after)``: whether a Board view ``after`` seconds later starts a refresh."""
    gate = view_refresh.ViewRefresh(clock=clock, spawn=lambda run: run())
    state = types.SimpleNamespace(board_view_refresh=gate)
    cfg = types.SimpleNamespace(github_owner=OWNER)

    def poll(after: float) -> bool:
        clock.now += after
        return view_refresh.on_view(state, cfg)

    return poll


@pytest.fixture
def no_sweeps(monkeypatch) -> None:
    monkeypatch.setattr(view_refresh, "start_side_sweeps", lambda cfg: None)


def test_a_secondary_limit_says_so_and_backs_off_15_30_then_60_minutes(clock, no_sweeps, monkeypatch, caplog):
    caplog.set_level(logging.INFO, logger=github_client.__name__)
    calls = _gh(monkeypatch, lambda argv: SECONDARY)
    poll = _gate(clock)
    assert poll(0) is True
    assert re.fullmatch(SLOW_DOWN, github_client.snapshot()["error"])
    assert len(calls) == 1, "nothing else is asked once GitHub says slow down"
    assert "request id ABCD:12:34, backing off 900 s" in caplog.text

    for wait in (900, 1800, 3600, 3600):
        assert poll(TTL + 1) is False, "the TTL alone no longer allows a read"
        assert poll(wait - TTL - 2) is False
        assert poll(2) is True

    _gh(monkeypatch)
    github_client.refresh(OWNER)  # the ↻ tap still runs, and a good read clears the wait
    assert github_client.snapshot()["error"] is None
    assert github_client.backoff_seconds_left() == 0
    _gh(monkeypatch, lambda argv: SECONDARY)
    github_client.refresh(OWNER)
    assert github_client.backoff_seconds_left() == 900, "and the schedule starts over"


@pytest.mark.parametrize("header, wait", [("Retry-After: 1200", 1200), ("retry-after: 5", TTL)])
def test_a_retry_after_is_honoured_never_below_the_ttl(clock, monkeypatch, header, wait):
    _gh(monkeypatch, lambda argv: f"HTTP 429: slow down. {header}")
    assert re.fullmatch(SLOW_DOWN, github_client.refresh(OWNER)["error"])
    assert github_client.backoff_seconds_left() == wait


def test_a_plain_failure_keeps_its_own_message_and_the_normal_wait(clock, no_sweeps, monkeypatch):
    _gh(monkeypatch, lambda argv: "HTTP 401: Bad credentials")
    poll = _gate(clock)
    assert poll(0) is True
    assert "exited 1: HTTP 401: Bad credentials" in github_client.snapshot()["error"]
    assert poll(TTL + 1) is True


@pytest.mark.parametrize("limited, kept", [("--merged", False), ("--label", True)])
def test_a_limit_in_a_search_that_may_fail_alone_still_backs_off(clock, monkeypatch, limited, kept):
    """The merged-PR search stops the refresh; the last one (perf reviews) keeps what was read."""
    calls = _gh(monkeypatch, lambda argv: SECONDARY if limited in argv else "")
    snap = github_client.refresh(OWNER)
    assert re.fullmatch(SLOW_DOWN, snap["error"])
    assert (snap["fetched_at"] is not None) is kept
    assert limited in calls[-1]
    assert github_client.backoff_seconds_left() == 900


def test_searches_are_spaced_and_wait_for_the_side_sweeps(clock, monkeypatch):
    order: list = []
    monkeypatch.setattr(github_client, "SEARCH_GAP_SECONDS", 1.0)
    monkeypatch.setattr(view_refresh, "start_side_sweeps", lambda cfg: order.append("sweeps"))
    for module in (view_refresh.owner_checks, view_refresh.ci_runs):
        monkeypatch.setattr(module, "join_refresh", lambda timeout: order.append("joined") or True)
    calls = _gh(monkeypatch, lambda argv: order.append("gh") or "")

    view_refresh.refresh_all(types.SimpleNamespace(github_owner=OWNER))

    assert order[:4] == ["sweeps", "joined", "joined", "gh"]
    assert clock.slept == [1.0] * (len(calls) - 1)

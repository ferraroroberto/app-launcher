"""The leftover-worktree routes: the gate, the list and the refusals."""

from __future__ import annotations

import logging

import pytest

from app.webapp import worktree_sweep
from src.middleware import _terminal_guard_level
from src.worktrees.service import NotListed, Refused


@pytest.mark.parametrize("action", ["keep", "remove"])
def test_the_writes_are_passkey_gated(webapp_client, action):
    path = f"/api/board/worktrees/abc/{action}"
    assert _terminal_guard_level(path) == "passkey"
    assert webapp_client[0].post(path, json={"mark": "m"}).status_code == 403


def test_the_list_is_off_here_and_refusals_say_why(webapp_client, _bypass_gate, monkeypatch):
    client = webapp_client[0]
    assert client.get("/api/board/worktrees").json() == {"state": "off"}

    def keep(wid, mark):
        raise NotListed(wid) if wid == "gone" else Refused("It changed since you looked.")

    monkeypatch.setattr(worktree_sweep.RUNNER.sweep, "keep", keep)
    assert client.post("/api/board/worktrees/gone/keep", json={"mark": "m"}).status_code == 404
    refused = client.post("/api/board/worktrees/abc/keep", json={"mark": "m"})
    assert (refused.status_code, refused.json()["detail"]) == (409, "It changed since you looked.")
    assert client.get("/api/board/worktrees/gone/changes").status_code == 404


def test_the_sweeps_removal_lines_reach_a_file(webapp_client):
    """The tray discards stderr, so a logger with no file of its own leaves no trace."""
    handlers = logging.getLogger("src.worktrees.service").handlers
    assert any(h.baseFilename.endswith("worktree-sweep.log") for h in handlers if isinstance(h, logging.FileHandler))

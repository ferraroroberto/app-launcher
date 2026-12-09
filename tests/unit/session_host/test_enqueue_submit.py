"""A steer to a working Copilot session is queued with Copilot's enqueue key.

A working Copilot repaints its spinner for the whole turn, so the deferred
watcher's quiet window never arrives and the pasted steer sat unsent in the
composer until the turn ended or the 30 minute cap ran out. Copilot CLI has a
queue for this: its status row reads "ctrl+q enqueue" while a turn runs and the
composer holds text, and Ctrl+Q moves the text into a "Queued (N)" block. The
frames below are shaped on the ones a live probe saw (Copilot CLI 1.0.121).
"""

from __future__ import annotations

import pytest

from src.agents import enqueue_key_for
from src.session_host import PtySession
from src.session_host_input import (
    INPUT_DEFER_TIMEOUT,
    INPUT_OK,
    INPUT_UNVERIFIED,
    _normalize_echo,
)
from src.session_hosting import deferred_submit
from src.vt_snapshot import VtSnapshot
from tests.unit.session_host.test_bg_agents_submit import (  # noqa: F401 — fixtures
    _ScriptedPty,
    scripted,
)
from tests.unit.session_host.test_typeahead_submit import _STEER, _defer_steer

_CTRL_Q = "\x11"
_ROWS, _COLS = 24, 100
_STATUS_ROW = "\x1b[24;1H"
# The composer holding the pasted steer, and the status row a working Copilot
# paints under it.
_WORKING_WITH_TEXT = (
    "\x1b[2J\x1b[1;1H"
    + _STEER.replace("\n", "\r\n")
    + _STATUS_ROW
    + " ◎ Working · 146 B ctrl+c interrupt · ctrl+q enqueue"
)
# The same turn with nothing the agent could queue: no enqueue offer.
_WORKING_NO_OFFER = (
    "\x1b[2J\x1b[1;1H"
    + _STEER.replace("\n", "\r\n")
    + _STATUS_ROW
    + " ◎ Working · 146 B ctrl+c interrupt"
)
_QUEUED = (
    "\x1b[2J\x1b[1;1HQueued (1)\r\n └ "
    + _STEER.splitlines()[0]
    + _STATUS_ROW
    + " ◉ Working · 146 B ctrl+c interrupt"
)
_GLYPHS = "◎◉○●"


def _copilot(session: PtySession) -> None:
    session.agent = "copilot"
    session._vt = VtSnapshot(_ROWS, _COLS)


def _spinner(pty: _ScriptedPty, clock, *, seconds: float = 10**9, on_key=None):
    """A status row whose spinner glyph repaints every tick for ``seconds``,
    then silence: never quiet while it runs. ``on_key`` is painted once, the
    first tick after Ctrl+Q was written."""
    start = clock.now
    state = {"keyed": False}

    def _tick(n: int) -> None:
        if on_key is not None and _CTRL_Q in pty.writes and not state["keyed"]:
            state["keyed"] = True
            pty.paint(on_key)
        elif clock.now - start < seconds:
            pty.paint(f"{_STATUS_ROW}\x1b[2C{_GLYPHS[n % len(_GLYPHS)]}")

    return _tick


def test_a_steer_to_a_working_copilot_is_enqueued_not_left_waiting(scripted, monkeypatch):
    session, pty, clock = scripted
    _copilot(session)

    args, kw = _defer_steer(
        session,
        pty,
        clock,
        monkeypatch,
        _WORKING_WITH_TEXT,
        _spinner(pty, clock, on_key=_QUEUED),
    )
    session._run_deferred_submit(*args, **kw)

    assert pty.writes.count(_CTRL_Q) == 1
    assert pty.crs == 0
    assert session.last_input["reason"] == INPUT_OK
    assert session.last_input["queued"] is True
    assert session.last_input["submit_state"] == "confirmed"
    # Seconds, not the cap: it did not wait out the turn.
    assert session.last_input["waited_ms"] < 5_000
    assert session._composer.state()[0] is False


def test_an_enqueue_the_screen_never_shows_is_reported_unconfirmed(scripted, monkeypatch):
    session, pty, clock = scripted
    _copilot(session)

    args, kw = _defer_steer(
        session, pty, clock, monkeypatch, _WORKING_WITH_TEXT, _spinner(pty, clock)
    )
    session._run_deferred_submit(*args, **kw)

    assert pty.writes.count(_CTRL_Q) == 1
    assert session.last_input["reason"] == INPUT_UNVERIFIED
    assert session.last_input["submit_state"] == "unconfirmed"
    assert session.last_input["queued"] is False


def test_copilot_without_an_enqueue_offer_keeps_the_quiet_window(scripted, monkeypatch):
    """No "ctrl+q enqueue" on the status row means Ctrl+Q has nothing to queue
    (or the turn is over, where it would submit): the watcher waits for quiet
    and presses Enter as before."""
    session, pty, clock = scripted
    _copilot(session)

    args, kw = _defer_steer(
        session,
        pty,
        clock,
        monkeypatch,
        _WORKING_NO_OFFER,
        _spinner(pty, clock, seconds=10),
    )
    session._run_deferred_submit(*args, **kw)

    assert _CTRL_Q not in pty.writes
    assert pty.crs == 1
    assert session.last_input["reason"] == INPUT_OK
    assert session.last_input["queued"] is False


def test_an_agent_with_no_enqueue_key_never_gets_one(scripted, monkeypatch):
    """The same screen on an agent without an enqueue key keeps the old
    behaviour: nothing is pressed while it works, and the give-up is honest."""
    session, pty, clock = scripted
    _copilot(session)
    session.agent = "ssh"

    args, kw = _defer_steer(
        session, pty, clock, monkeypatch, _WORKING_WITH_TEXT, _spinner(pty, clock)
    )
    session._run_deferred_submit(*args, **kw)

    assert _CTRL_Q not in pty.writes
    assert pty.crs == 0
    assert session.last_input["reason"] == INPUT_DEFER_TIMEOUT


def test_the_enqueue_markers_survive_normalization():
    assert all(
        marker in _normalize_echo(_QUEUED)
        for marker in deferred_submit._ENQUEUE_QUEUED_MARKERS
    )
    assert deferred_submit._ENQUEUE_OFFER_MARKER in _normalize_echo(_WORKING_WITH_TEXT)


@pytest.mark.parametrize("agent", ["copilot", "ssh"])
def test_only_copilot_declares_an_enqueue_key(agent):
    assert enqueue_key_for(agent) == (_CTRL_Q if agent == "copilot" else "")

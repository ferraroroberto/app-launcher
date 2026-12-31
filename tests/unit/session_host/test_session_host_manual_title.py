"""Manual title override — a launcher-native rename (issue #458).

The one rename channel that works identically for every launcher-supported
agent, including a detached ``RemoteSession`` (no PTY, no OSC, no
first-prompt capture — see the ``RemoteSession`` docstring). Kept in-memory
on the session object, like ``live_title``/``prompt_title``, so it needs no
persistence or cleanup: it dies with the session.
"""

from __future__ import annotations

import time
from unittest.mock import MagicMock

from src.session_host import (
    _MANUAL_TITLE_MAX_CHARS,
    PtySession,
    SessionManager,
)


def _make_pty_session(manager: SessionManager, agent: str = "claude") -> PtySession:
    session = PtySession(
        session_id="sid-test",
        project_dir=r"C:\sample\app-launcher",
        name="app-launcher",
        flags="",
        started_at=time.time(),
        _loop=MagicMock(),
        _pty=MagicMock(name="PtyProcess"),
        agent=agent,
    )
    manager._sessions[session.session_id] = session
    return session


class _FakeCompleted:
    def __init__(self, stdout: str = "4321\n") -> None:
        self.stdout = stdout
        self.stderr = ""
        self.returncode = 0


def _make_remote_session(manager: SessionManager, tmp_path, monkeypatch):
    from src.session_hosting import remote

    monkeypatch.setattr(
        remote.subprocess, "run", lambda *a, **k: _FakeCompleted()
    )
    return manager.create_remote(str(tmp_path), "proj", "", "codex")


def test_rename_sets_manual_title_on_pty_session():
    mgr = SessionManager()
    session = _make_pty_session(mgr)

    result = mgr.rename(session.session_id, "my custom title")

    assert result is session
    assert session.manual_title == "my custom title"
    assert session.to_api()["manual_title"] == "my custom title"


def test_rename_clears_with_empty_title():
    mgr = SessionManager()
    session = _make_pty_session(mgr)
    mgr.rename(session.session_id, "first title")

    mgr.rename(session.session_id, "")

    assert session.manual_title == ""
    assert session.to_api()["manual_title"] == ""


def test_rename_strips_and_caps_length():
    mgr = SessionManager()
    session = _make_pty_session(mgr)

    mgr.rename(session.session_id, "  " + ("x" * (_MANUAL_TITLE_MAX_CHARS + 20)) + "  ")

    assert session.manual_title == "x" * (_MANUAL_TITLE_MAX_CHARS - 1) + "…"


def test_rename_keeps_a_long_lane_name_whole():
    mgr = SessionManager()
    session = _make_pty_session(mgr)
    name = "demo#52 Data model: real links between companies, offers and contacts"

    mgr.rename(session.session_id, name)

    assert session.manual_title == name


def test_rename_unknown_session_returns_none():
    mgr = SessionManager()
    assert mgr.rename("no-such-session", "title") is None


def test_rename_works_on_detached_remote_session(tmp_path, monkeypatch):
    """The one title channel that reaches a RemoteSession — no PTY needed."""
    mgr = SessionManager()
    session = _make_remote_session(mgr, tmp_path, monkeypatch)

    result = mgr.rename(session.session_id, "detached rename")

    assert result is session
    assert session.manual_title == "detached rename"
    assert session.to_api()["manual_title"] == "detached rename"


def test_manual_title_defaults_empty_in_to_api():
    mgr = SessionManager()
    session = _make_pty_session(mgr)
    assert session.to_api()["manual_title"] == ""


def test_manual_title_survives_the_first_prompt_capture():
    """#1579: a dispatched lane is renamed before its launch command is
    captured as the first-prompt title (#266); the rename must still stand."""
    mgr = SessionManager()
    session = _make_pty_session(mgr)
    mgr.rename(session.session_id, "repo#7 Some issue")

    session._finalize_prompt_title_with("Issue 7 from repo brief")

    api = session.to_api()
    assert api["manual_title"] == "repo#7 Some issue"
    assert api["prompt_title"] == "Issue 7 from repo brief"


# --- rename never touches the live PTY (issue #555) ---------------------------


def test_rename_never_writes_to_the_pty():
    """A rename is a pure ``manual_title`` set — it must never type anything
    into the live PTY. The agent-native ``/rename`` injection (#503) was
    removed in #555 as unfixably racy against the TUI: its ESC interrupted
    the agent's active turn and its CR often failed to submit, leaving the
    rename text stuck (and duplicated) in the prompt (#551/#553)."""
    mgr = SessionManager()
    session = _make_pty_session(mgr, agent="claude")

    mgr.rename(session.session_id, "my custom title")

    assert session.manual_title == "my custom title"
    session._pty.write.assert_not_called()
    assert not hasattr(session, "inject_rename")

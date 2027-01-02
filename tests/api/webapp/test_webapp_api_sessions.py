"""/api/claude-code/sessions — list + stop (kill/quit/interrupt modes)."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect
from websockets.exceptions import InvalidHandshake

from tests._pc_trust import treat_testclient_as_pc

#: No session: nothing to join.
_EMPTY = {"sessions": [], "chief_questions": 0, "owner_checks": None, "stale": False}


class TestListSessions:
    def test_empty_list_when_session_host_returns_none(self, webapp_client):
        client, _, overrides = webapp_client
        overrides["session"].list_sessions.return_value = []
        resp = client.get("/api/claude-code/sessions")
        assert resp.status_code == 200
        body = resp.json()
        assert body.pop("age_seconds") >= 0
        assert body == _EMPTY

    def test_lists_sessions_from_session_host(self, webapp_client):
        client, _, overrides = webapp_client
        overrides["session"].list_sessions.return_value = [
            {
                "session_id": "abc-123",
                "kind": "pty",
                "name": "MyProject",
                "project_dir": "C:\\stub",
            }
        ]
        resp = client.get("/api/claude-code/sessions")
        assert resp.status_code == 200
        sessions = resp.json()["sessions"]
        assert len(sessions) == 1
        assert sessions[0]["session_id"] == "abc-123"

    def test_each_session_carries_its_model_display_name(self, webapp_client):
        """#1383: derived webapp-side from the spawn flags (the session-host
        reports no model field); no ``--model`` flag -> ``None``, never a guess."""
        client, _, overrides = webapp_client
        overrides["session"].list_sessions.return_value = [
            {"session_id": "a", "kind": "pty", "agent": "claude",
             "name": "p", "project_dir": "C:\\stub",
             "flags": "--permission-mode auto --model opus"},
            {"session_id": "b", "kind": "pty", "agent": "claude",
             "name": "p", "project_dir": "C:\\stub2",
             "flags": "--permission-mode auto"},
        ]
        sessions = client.get("/api/claude-code/sessions").json()["sessions"]
        assert [s["model"] for s in sessions] == ["Opus", None]

    def test_an_agy_row_is_named_before_any_config_load(self, webapp_client):
        """The catalog is cold here, as after a restart."""
        client, _, overrides = webapp_client
        overrides["session"].list_sessions.return_value = [
            {"session_id": "a", "kind": "pty", "agent": "antigravity",
             "name": "p", "project_dir": "C:\\stub",
             "flags": "--model gemini-4-neon --effort low"},
        ]
        sessions = client.get("/api/claude-code/sessions").json()["sessions"]
        assert sessions[0]["model"] == "Gemini 4 Neon"

    def test_session_host_error_returns_empty_not_500(self, webapp_client):
        """When session-host is down, the SPA should still render — the
        list endpoint logs and returns empty rather than 500ing."""
        client, _, overrides = webapp_client
        sess = overrides["session"]
        sess.list_sessions.side_effect = sess.SessionHostError(
            "session-host unreachable", status=503
        )
        resp = client.get("/api/claude-code/sessions")
        assert resp.status_code == 200
        body = resp.json()
        assert body.pop("age_seconds") >= 0
        assert body == _EMPTY


class TestSharedSessionName:
    """#396: the Coding tab's list is joined with the same cwd-keyed shared
    title (fleet-config#302) the Board tab reads, so a live session shows
    an identical title on both tabs."""

    def test_matched_state_row_attaches_shared_name(self, webapp_client):
        client, app, overrides = webapp_client
        overrides["session"].list_sessions.return_value = [
            {
                "session_id": "abc-123",
                "kind": "pty",
                "name": "demo-app",
                "project_dir": "E:/sample/demo-app",
                "live_title": "",
                "prompt_title": "",
                "started_at": "2026-07-08T10:00:00Z",
            }
        ]
        state_file = Path(app.state.webapp_config.sessions_state_file)
        state_file.write_text(json.dumps({
            "t-uuid": {
                "project": "demo-app", "status": "needs-you",
                "cwd": "E:/sample/demo-app",
                "name": "Fixing the chunk merge bug",
                "name_source": None,
                "updated_at": (
                    datetime.now(timezone.utc) - timedelta(minutes=3)
                ).isoformat(timespec="seconds").replace("+00:00", "Z"),
            },
        }), encoding="utf-8")

        resp = client.get("/api/claude-code/sessions")
        assert resp.status_code == 200
        sessions = resp.json()["sessions"]
        assert len(sessions) == 1
        assert sessions[0]["shared_name"] == "Fixing the chunk merge bug"
        assert sessions[0]["shared_name_source"] is None
        # The session-host's own fields still ride through untouched.
        assert sessions[0]["session_id"] == "abc-123"
        assert sessions[0]["live_title"] == ""

    def test_no_state_file_shared_name_is_none(self, webapp_client):
        """No sessions-state.json at all (hooks not writing yet) → the
        join degrades gracefully, same contract as the Board tab."""
        client, _, overrides = webapp_client
        overrides["session"].list_sessions.return_value = [
            {
                "session_id": "abc-123",
                "kind": "pty",
                "name": "demo-app",
                "project_dir": "E:/sample/demo-app",
            }
        ]
        resp = client.get("/api/claude-code/sessions")
        assert resp.status_code == 200
        sessions = resp.json()["sessions"]
        assert sessions[0]["shared_name"] is None
        assert sessions[0]["shared_name_source"] is None

    def test_empty_session_list_skips_state_read(self, webapp_client):
        """No live sessions → nothing to join; must still return []."""
        client, _, overrides = webapp_client
        overrides["session"].list_sessions.return_value = []
        resp = client.get("/api/claude-code/sessions")
        assert resp.status_code == 200
        body = resp.json()
        assert body.pop("age_seconds") >= 0
        assert body == _EMPTY


class TestBoardPlacement:
    """#1434: each session carries the Board's column and status, so the
    Coding tab's rows show "needs you" / "stalled" from its own poll. A
    placement that cannot be worked out is ``None`` (unknown), never a
    default column."""

    _LIVE = [
        {"session_id": "a", "kind": "pty", "name": "p", "project_dir": "C:\a"},
        {"session_id": "b", "kind": "pty", "name": "q", "project_dir": "C:\b"},
    ]

    def test_placed_sessions_carry_column_and_status(self, webapp_client, monkeypatch):
        from src import board
        client, _, overrides = webapp_client
        overrides["session"].list_sessions.return_value = list(self._LIVE)
        monkeypatch.setattr(
            board, "session_board_columns",
            lambda *a, **k: {
                "a": {"column": "your_turn", "status": "stalled", "age_seconds": 540},
            },
        )
        sessions = client.get("/api/claude-code/sessions").json()["sessions"]
        by_id = {s["session_id"]: s for s in sessions}
        assert by_id["a"]["board_column"] == "your_turn"
        assert by_id["a"]["board_status"] == "stalled"
        # The Board card's last-activity age rides along (#1580).
        assert by_id["a"]["board_age_seconds"] == 540
        assert by_id["b"]["board_column"] is None
        assert by_id["b"]["board_status"] is None
        assert by_id["b"]["board_age_seconds"] is None

    def test_context_percent_is_the_statuslines_file(self, webapp_client, monkeypatch, tmp_path):
        from src import board
        client, cfg, overrides = webapp_client
        overrides["session"].list_sessions.return_value = list(self._LIVE)
        monkeypatch.setattr(client.app.state.webapp_config, "sessions_state_file",
                            str(tmp_path / "sessions-state.json"))
        monkeypatch.setattr(board, "state_sid_for_session", lambda live, rows, sid: f"conv-{sid}")
        folder = tmp_path / "session-context"
        folder.mkdir()
        (folder / "conv-a.json").write_text('{"used_percentage": 41.6}', encoding="utf-8")
        sessions = client.get("/api/claude-code/sessions").json()["sessions"]
        # No file is unknown, never zero.
        assert {s["session_id"]: s["context_percent"] for s in sessions} == {"a": 42, "b": None}

    def test_failed_placement_is_unknown_not_a_500(self, webapp_client, monkeypatch):
        from src import board

        def _boom(*a, **k):
            raise RuntimeError("transcript unreadable")

        client, _, overrides = webapp_client
        overrides["session"].list_sessions.return_value = list(self._LIVE)
        monkeypatch.setattr(board, "session_board_columns", _boom)
        resp = client.get("/api/claude-code/sessions")
        assert resp.status_code == 200
        for sess in resp.json()["sessions"]:
            assert sess["board_column"] is None
            assert sess["board_status"] is None
            assert sess["board_age_seconds"] is None


class TestRestartVerdict:
    """Each session carries ``restart``: ``None`` where the session menu may
    offer Restart, the reason otherwise, so the item shows only where the
    restart route would act."""

    def test_the_verdict_follows_the_agent_the_kind_and_the_conversation(
        self, webapp_client, monkeypatch
    ):
        from src import board
        client, _, overrides = webapp_client
        live = [
            {"session_id": "a", "kind": "pty", "agent": "claude", "project_dir": "<root>/a", "alive": True},
            {"session_id": "b", "kind": "pty", "agent": "codex", "project_dir": "<root>/b", "alive": True},
            {"session_id": "c", "kind": "remote", "agent": "claude", "project_dir": "<root>/c", "alive": True},
            {"session_id": "d", "kind": "pty", "agent": "claude", "project_dir": "<root>/d", "alive": True},
        ]
        overrides["session"].list_sessions.return_value = live
        monkeypatch.setattr(board, "session_board_columns", lambda *a, **k: {})
        monkeypatch.setattr(
            board, "state_sid_for_session",
            lambda sessions, rows, sid: None if sid == "d" else "conv-" + sid)
        by_id = {s["session_id"]: s["restart"]
                 for s in client.get("/api/claude-code/sessions").json()["sessions"]}
        assert by_id["a"] is None
        assert by_id["b"] == "Restart resumes Claude conversations only"
        assert by_id["c"].startswith("Detached session")
        assert by_id["d"] == "This session's conversation id is not known yet"


class TestComposerDirty:
    """#1643: the session-host's ``composer_dirty`` passes through as-is, and
    a session-host older than #1643 (no such field) reads as unknown."""

    def test_new_host_values_pass_through(self, webapp_client):
        client, _, overrides = webapp_client
        overrides["session"].list_sessions.return_value = [
            {"session_id": "a", "kind": "pty", "name": "p", "project_dir": "C:\\a",
             "composer_dirty": True, "composer_dirty_since": 1700000000.5},
            {"session_id": "b", "kind": "pty", "name": "q", "project_dir": "C:\\b",
             "composer_dirty": False, "composer_dirty_since": None},
        ]
        by_id = {
            s["session_id"]: s
            for s in client.get("/api/claude-code/sessions").json()["sessions"]
        }
        assert by_id["a"]["composer_dirty"] is True
        assert by_id["a"]["composer_dirty_since"] == 1700000000.5
        assert by_id["b"]["composer_dirty"] is False
        assert by_id["b"]["composer_dirty_since"] is None

    def test_old_host_without_the_field_reads_as_unknown(self, webapp_client):
        client, _, overrides = webapp_client
        overrides["session"].list_sessions.return_value = [
            {"session_id": "a", "kind": "pty", "name": "p", "project_dir": "C:\\a"},
        ]
        resp = client.get("/api/claude-code/sessions")
        assert resp.status_code == 200
        (sess,) = resp.json()["sessions"]
        assert sess["composer_dirty"] is None
        assert sess["composer_dirty_since"] is None


class TestLastTurn:
    """#1647: ``last_turn_at`` is the transcript's newest real turn, so a PTY
    that repainted a moment ago (``last_output_at``) does not read as active."""

    def test_sessions_carry_the_transcript_turn_not_the_pty_paint(
        self, webapp_client, monkeypatch, tmp_path
    ):
        import json
        import time

        from src import board

        client, _, overrides = webapp_client
        turn = time.time() - 4 * 3600
        transcript = tmp_path / "t.jsonl"
        transcript.write_text(json.dumps({
            "type": "assistant",
            "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(turn)),
            "message": {"role": "assistant", "content": [{"type": "text", "text": "hi"}]},
        }) + "\n", encoding="utf-8")
        overrides["session"].list_sessions.return_value = [
            {"session_id": "a", "kind": "pty", "agent": "claude", "name": "p",
             "project_dir": "C:/a", "last_output_at": time.time() - 5},
            {"session_id": "b", "kind": "pty", "agent": "claude", "name": "q",
             "project_dir": "C:/b", "last_output_at": time.time() - 5},
        ]
        monkeypatch.setattr(board, "read_sessions_state", lambda _p: {"rows": {
            "ra": {"cwd": "C:/a", "project": "a", "status": "idle", "transcript_path": str(transcript)},
        }})
        monkeypatch.setattr(board, "session_board_columns", lambda *a, **k: {})
        by_id = {s["session_id"]: s for s in client.get("/api/claude-code/sessions").json()["sessions"]}
        assert abs(by_id["a"]["last_turn_at"] - turn) < 2
        assert by_id["b"]["last_turn_at"] is None


class TestStopSession:
    def test_kill_mode_forwarded_to_session_client(self, webapp_client):
        client, _, overrides = webapp_client
        sess = overrides["session"]
        sess.stop.return_value = {"ok": True, "mode": "kill"}
        resp = client.post(
            "/api/claude-code/sessions/abc-123/stop",
            json={"mode": "kill"},
        )
        assert resp.status_code == 200
        # Exact arg shape — session-host port from default config + sid +
        # mode — mirrors session_client.stop signature (issue #253 dropped
        # the close_window axis; every stop now closes).
        sess.stop.assert_called_once_with(8446, "abc-123", "kill")

    def test_quit_mode_forwarded_to_session_client(self, webapp_client):
        client, _, overrides = webapp_client
        sess = overrides["session"]
        sess.stop.return_value = {"ok": True}
        resp = client.post(
            "/api/claude-code/sessions/abc-123/stop",
            json={"mode": "quit"},
        )
        assert resp.status_code == 200
        sess.stop.assert_called_once_with(8446, "abc-123", "quit")

    def test_default_mode_is_quit(self, webapp_client):
        """Empty body → mode falls back to quit per the endpoint contract."""
        client, _, overrides = webapp_client
        sess = overrides["session"]
        sess.stop.return_value = {"ok": True}
        resp = client.post(
            "/api/claude-code/sessions/abc-123/stop", json={}
        )
        assert resp.status_code == 200
        sess.stop.assert_called_once_with(8446, "abc-123", "quit")

    def test_session_host_error_maps_to_http_status(self, webapp_client):
        client, _, overrides = webapp_client
        sess = overrides["session"]
        sess.stop.side_effect = sess.SessionHostError(
            "no such session", status=404
        )
        resp = client.post(
            "/api/claude-code/sessions/missing/stop",
            json={"mode": "kill"},
        )
        assert resp.status_code == 404
        assert "no such session" in resp.json()["detail"]


class TestStopSessionMirrorClose:
    """Issue #20 / #253: every stop must also dismiss the PC mirror window.

    Since #253 unified the button, every stop closes the window, so the
    webapp's stop route always asks ``launcher.close_mirror_window`` to
    PostMessage WM_CLOSE to the stashed HWND, on top of the cooperative
    WS-shutdown frame the session-host fires. Either path is enough on its
    own — both run because the cooperative one is silent if the page is
    unresponsive, and the Win32 one is silent if the HWND was never
    captured (e.g. launch came from the PC itself).
    """

    def test_mirror_close_always_invoked_and_stop_forwarded(
        self, webapp_client, monkeypatch
    ):
        client, _, overrides = webapp_client
        sess = overrides["session"]
        sess.stop.return_value = {"ok": True, "mode": "quit"}
        # Stub the launcher hook the sessions router will call.
        from app.webapp.routers.sessions import sessions as sessions_router
        mock_close = MagicMock(return_value=True)
        monkeypatch.setattr(
            sessions_router.launcher, "close_mirror_window", mock_close
        )

        resp = client.post(
            "/api/claude-code/sessions/abc-123/stop",
            json={"mode": "quit"},
        )

        assert resp.status_code == 200
        # Even a plain graceful quit closes the mirror window now (#253).
        mock_close.assert_called_once_with("abc-123")
        sess.stop.assert_called_once_with(8446, "abc-123", "quit")

    def test_mirror_close_no_stashed_hwnd_still_forwards(
        self, webapp_client, monkeypatch
    ):
        """When the HWND lookup never captured one (launch from PC, or
        the title-set race lost), the mirror-close is a no-op but the
        session-host stop still goes through — cooperative WS shutdown
        is the fallback path."""
        client, _, overrides = webapp_client
        sess = overrides["session"]
        sess.stop.return_value = {"ok": True}
        from app.webapp.routers.sessions import sessions as sessions_router
        # close_mirror_window returns False — HWND was never stashed.
        mock_close = MagicMock(return_value=False)
        monkeypatch.setattr(
            sessions_router.launcher, "close_mirror_window", mock_close
        )

        resp = client.post(
            "/api/claude-code/sessions/abc-123/stop",
            json={"mode": "kill"},
        )

        assert resp.status_code == 200
        mock_close.assert_called_once_with("abc-123")
        sess.stop.assert_called_once_with(8446, "abc-123", "kill")

    def test_mirror_close_failure_does_not_break_stop(
        self, webapp_client, monkeypatch
    ):
        """If WM_CLOSE PostMessage blows up, the stop request must still
        succeed — the session-host kill is the load-bearing part."""
        client, _, overrides = webapp_client
        sess = overrides["session"]
        sess.stop.return_value = {"ok": True}
        from app.webapp.routers.sessions import sessions as sessions_router
        mock_close = MagicMock(side_effect=OSError("hwnd is rubbish"))
        monkeypatch.setattr(
            sessions_router.launcher, "close_mirror_window", mock_close
        )

        resp = client.post(
            "/api/claude-code/sessions/abc-123/stop",
            json={"mode": "kill"},
        )

        assert resp.status_code == 200
        sess.stop.assert_called_once_with(8446, "abc-123", "kill")

    def test_mirror_close_runs_off_the_event_loop(
        self, webapp_client, monkeypatch
    ):
        """close_mirror_window does the same blocking Win32
        EnumWindows/GetWindowText/PostMessage walk this file's other
        session-host calls (mirror_claude_session's own spawn/focus,
        .stop, .submit_input, .write) are all offloaded to a named pool
        (issue #755) — a stall here would otherwise
        stall every other live session's WebSocket pump on the
        single-worker loop.
        """
        client, _, overrides = webapp_client
        sess = overrides["session"]
        sess.stop.return_value = {"ok": True}
        from app.webapp.routers.sessions import sessions as sessions_router
        mock_close = MagicMock(return_value=True)
        monkeypatch.setattr(
            sessions_router.launcher, "close_mirror_window", mock_close
        )

        offloaded: list = []
        real_run_on = sessions_router.run_on

        async def spy_run_on(pool, func, *args, **kwargs):
            offloaded.append(func)
            return await real_run_on(pool, func, *args, **kwargs)

        monkeypatch.setattr(sessions_router, "run_on", spy_run_on)

        resp = client.post(
            "/api/claude-code/sessions/abc-123/stop",
            json={"mode": "quit"},
        )

        assert resp.status_code == 200
        assert mock_close in offloaded, (
            "close_mirror_window must run on a worker pool, not "
            "directly on the event loop"
        )


class TestRenameSession:
    """Issue #458: a launcher-native rename that wins over every
    auto-derived title source, proxied straight through to the session-host.
    """

    def test_title_forwarded_to_session_client(self, webapp_client):
        client, _, overrides = webapp_client
        sess = overrides["session"]
        sess.rename.return_value = {"session_id": "abc-123", "manual_title": "custom"}
        resp = client.post(
            "/api/claude-code/sessions/abc-123/rename",
            json={"title": "custom"},
        )
        assert resp.status_code == 200
        assert resp.json() == {"session_id": "abc-123", "manual_title": "custom"}
        sess.rename.assert_called_once_with(8446, "abc-123", "custom")

    def test_empty_title_clears_override(self, webapp_client):
        client, _, overrides = webapp_client
        sess = overrides["session"]
        sess.rename.return_value = {"session_id": "abc-123", "manual_title": ""}
        resp = client.post(
            "/api/claude-code/sessions/abc-123/rename",
            json={"title": ""},
        )
        assert resp.status_code == 200
        sess.rename.assert_called_once_with(8446, "abc-123", "")

    def test_missing_body_defaults_to_empty_title(self, webapp_client):
        client, _, overrides = webapp_client
        sess = overrides["session"]
        sess.rename.return_value = {"session_id": "abc-123", "manual_title": ""}
        resp = client.post("/api/claude-code/sessions/abc-123/rename", json={})
        assert resp.status_code == 200
        sess.rename.assert_called_once_with(8446, "abc-123", "")

    def test_session_host_error_maps_to_http_status(self, webapp_client):
        client, _, overrides = webapp_client
        sess = overrides["session"]
        sess.rename.side_effect = sess.SessionHostError(
            "no such session", status=404
        )
        resp = client.post(
            "/api/claude-code/sessions/missing/rename",
            json={"title": "x"},
        )
        assert resp.status_code == 404
        assert "no such session" in resp.json()["detail"]


class TestMirrorSession:
    """Issue #282: a desktop click on an existing session opens (or focuses)
    the same dedicated Edge mirror window the new-session launch opens, instead
    of rendering the terminal in the controlling browser."""

    def test_open_invokes_launcher_and_reports_opened(
        self, webapp_client, monkeypatch
    ):
        client, app, _ = webapp_client
        app.state.webapp_config.claude_show_local_window = True
        from app.webapp.routers.sessions import sessions as sessions_router
        mock_open = MagicMock(return_value="opened")
        monkeypatch.setattr(
            sessions_router.launcher, "open_or_focus_mirror_window", mock_open
        )

        resp = client.post("/api/claude-code/sessions/abc-123/mirror")

        assert resp.status_code == 200
        assert resp.json() == {"mirrored": True, "action": "opened"}
        # Called with the loopback mirror URL (no cert in tests → http) + sid.
        url, sid = mock_open.call_args.args
        assert sid == "abc-123"
        assert url.startswith("http") and "/?terminal=abc-123" in url

    def test_focus_reports_focused(self, webapp_client, monkeypatch):
        client, app, _ = webapp_client
        app.state.webapp_config.claude_show_local_window = True
        from app.webapp.routers.sessions import sessions as sessions_router
        monkeypatch.setattr(
            sessions_router.launcher,
            "open_or_focus_mirror_window",
            MagicMock(return_value="focused"),
        )

        resp = client.post("/api/claude-code/sessions/abc-123/mirror")

        assert resp.status_code == 200
        assert resp.json() == {"mirrored": True, "action": "focused"}

    def test_disabled_mirroring_returns_not_mirrored_without_spawning(
        self, webapp_client, monkeypatch
    ):
        """With local-window mirroring off, the endpoint opens nothing and the
        client falls back to the in-page terminal (old behaviour preserved)."""
        client, app, _ = webapp_client
        app.state.webapp_config.claude_show_local_window = False
        from app.webapp.routers.sessions import sessions as sessions_router
        mock_open = MagicMock()
        monkeypatch.setattr(
            sessions_router.launcher, "open_or_focus_mirror_window", mock_open
        )

        resp = client.post("/api/claude-code/sessions/abc-123/mirror")

        assert resp.status_code == 200
        assert resp.json()["mirrored"] is False
        mock_open.assert_not_called()


class TestProxySessionWS:
    """Issue #61: an upstream WS handshake rejection must not escape.

    When the session-host rejects the upstream WS upgrade at the HTTP
    layer (e.g. 403 for a reaped/unknown session, raised by the
    ``websockets`` client as ``InvalidStatus`` — a subclass of
    ``InvalidHandshake``), the proxy must close the browser socket
    cleanly with code 4502 rather than raising an unhandled ASGI
    exception with a full traceback in the webapp log.
    """

    def _patch_loopback(self, sessions_router, monkeypatch):
        """TestClient connects as host 'testclient'; treat it as loopback
        so the Tailscale/passkey gate is skipped and the proxy reaches
        the upstream ``ws_connect`` call under test.

        The gate is ``middleware.ws_terminal_gate`` (#1627, shared with
        ``desktop_screen.screen_ws``), which asks ``trust.is_pc_itself``.
        """
        treat_testclient_as_pc(monkeypatch)

    def _upstream_url_for(self, client, sessions_router, monkeypatch, query):
        """Connect a loopback client and return the upstream URL it chose."""
        self._patch_loopback(sessions_router, monkeypatch)
        seen = []

        class _RecordingConnect:
            def __init__(self, url, *args, **kwargs) -> None:
                seen.append(url)

            async def __aenter__(self):
                raise OSError("recorded, not connected")

            async def __aexit__(self, *exc) -> bool:
                return False

        monkeypatch.setattr(sessions_router, "ws_connect", _RecordingConnect)
        # The fixture mocks the session client; build the real upstream URL.
        from src.clients.session import ws_url
        monkeypatch.setattr(sessions_router.session_client, "ws_url", ws_url)
        # A real loopback peer address, as a local browser or tunnel has.
        loopback = TestClient(client.app, client=("127.0.0.1", 50000))
        with pytest.raises(WebSocketDisconnect):
            with loopback.websocket_connect(
                "/api/claude-code/sessions/role-sid/ws" + query
            ) as ws:
                ws.receive_text()
        assert len(seen) == 1
        return seen[0]

    def test_loopback_in_page_terminal_attaches_as_phone(
        self, webapp_client, monkeypatch
    ):
        """A loopback in-page terminal (a desktop browser on the PC) must
        drive the PTY size. Attached as role=pc, the session-host drops its
        resize frames and a full-screen TUI paints against the wrong grid."""
        client, _, _ = webapp_client
        from app.webapp.routers.sessions import sessions as sessions_router
        url = self._upstream_url_for(client, sessions_router, monkeypatch, "")
        assert url.endswith("role=phone"), url

    def test_mirror_window_declares_pc(self, webapp_client, monkeypatch):
        client, _, _ = webapp_client
        from app.webapp.routers.sessions import sessions as sessions_router
        url = self._upstream_url_for(
            client, sessions_router, monkeypatch, "?role=pc"
        )
        assert url.endswith("role=pc"), url

    def test_upstream_handshake_rejection_closes_4502(
        self, webapp_client, monkeypatch
    ):
        client, _, _ = webapp_client
        from app.webapp.routers.sessions import sessions as sessions_router
        self._patch_loopback(sessions_router, monkeypatch)

        class _RejectingConnect:
            """Stand-in for ``ws_connect`` whose handshake is rejected."""

            def __init__(self, *args, **kwargs) -> None:
                pass

            async def __aenter__(self):
                raise InvalidHandshake("simulated session-host 403")

            async def __aexit__(self, *exc) -> bool:
                return False

        monkeypatch.setattr(sessions_router, "ws_connect", _RejectingConnect)

        with pytest.raises(WebSocketDisconnect) as excinfo:
            with client.websocket_connect(
                "/api/claude-code/sessions/reaped-sid/ws"
            ) as ws:
                ws.receive_text()
        assert excinfo.value.code == 4502

    def test_upstream_unreachable_still_closes_4502(
        self, webapp_client, monkeypatch
    ):
        """Regression guard: the existing OSError path (session-host not
        listening at all) keeps mapping to the same 4502 close."""
        client, _, _ = webapp_client
        from app.webapp.routers.sessions import sessions as sessions_router
        self._patch_loopback(sessions_router, monkeypatch)

        class _UnreachableConnect:
            def __init__(self, *args, **kwargs) -> None:
                pass

            async def __aenter__(self):
                raise OSError("connection refused")

            async def __aexit__(self, *exc) -> bool:
                return False

        monkeypatch.setattr(sessions_router, "ws_connect", _UnreachableConnect)

        with pytest.raises(WebSocketDisconnect) as excinfo:
            with client.websocket_connect(
                "/api/claude-code/sessions/no-host-sid/ws"
            ) as ws:
                ws.receive_text()
        assert excinfo.value.code == 4502

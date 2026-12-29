"""POST /api/board/issues/start: the server-built /issue-<mode> <N> prompt, the dispatch brief and chief-managed marking."""

from __future__ import annotations

import re
from pathlib import Path
from unittest.mock import MagicMock

import pytest

# ------------------------------------------------------------- issue start


class TestIssueStart:

    @pytest.fixture
    def _spawn(self, webapp_client, monkeypatch):
        from app.webapp.routers.board import board as board_router
        captured: dict = {}

        def fake_spawn(project_dir, name, flags, port, kind, agent, rows, cols,
                       history_lines=None):
            captured.update(
                project_dir=project_dir, name=name, flags=flags,
                port=port, kind=kind, agent=agent, rows=rows, cols=cols,
                history_lines=history_lines,
            )
            return {"session_id": "spawned-1", "kind": "pty", "name": name}

        monkeypatch.setattr(board_router, "spawn_claude_session", fake_spawn)
        return captured

    def test_builds_server_side_prompt(self, webapp_client, _bypass_gate, _spawn):
        client, _, overrides = webapp_client
        (overrides["tmp_projects_dir"] / "myrepo").mkdir()
        resp = client.post(
            "/api/board/issues/start",
            json={"repo": "MyRepo", "number": 42, "mode": "start"},
        )
        assert resp.status_code == 200
        assert _spawn["flags"].endswith(' "/issue-start 42"')
        assert Path(_spawn["project_dir"]).name == "myrepo"
        assert _spawn["kind"] == "pty" and _spawn["agent"] == "claude"
        assert resp.json()["session"]["session_id"] == "spawned-1"

    @pytest.mark.parametrize(
        "headers, expected",
        [({}, "lane"), ({"user-agent": "Mozilla/5.0", "sec-fetch-site": "same-origin"}, "owner")],
    )
    def test_the_session_open_is_counted_under_who_started_it(
        self, webapp_client, _bypass_gate, _spawn, monkeypatch, headers, expected
    ):
        """A chief dispatch (a script, a chief alive) opens a lane; a page's tap is yours."""
        from app.webapp.routers import _helpers
        from app.webapp.routers.board import board_chief

        async def chief_alive(*args):
            return True

        opened: list = []
        monkeypatch.setattr(board_chief, "_mark_chief_managed", chief_alive)
        monkeypatch.setattr(
            _helpers, "record_session_open",
            lambda db, origin, device: opened.append(origin))
        client, _, overrides = webapp_client
        (overrides["tmp_projects_dir"] / "myrepo").mkdir()
        client.post(
            "/api/board/issues/start", headers=headers,
            json={"repo": "myrepo", "number": 3, "mode": "start", "in_page": bool(headers)},
        )
        assert opened == [expected]

    def test_yolo_mode(self, webapp_client, _bypass_gate, _spawn):
        client, _, overrides = webapp_client
        (overrides["tmp_projects_dir"] / "myrepo").mkdir()
        client.post(
            "/api/board/issues/start",
            json={"repo": "myrepo", "number": 7, "mode": "yolo"},
        )
        assert _spawn["flags"].endswith(' "/issue-yolo 7"')

    def test_rejects_bad_mode_and_number(self, webapp_client, _bypass_gate, _spawn):
        client, _, overrides = webapp_client
        (overrides["tmp_projects_dir"] / "myrepo").mkdir()
        base = {"repo": "myrepo", "number": 1, "mode": "start"}
        assert client.post(
            "/api/board/issues/start", json={**base, "mode": "add; rm -rf"}
        ).status_code == 400
        assert client.post(
            "/api/board/issues/start", json={**base, "number": "abc"}
        ).status_code == 400
        assert client.post(
            "/api/board/issues/start", json={**base, "number": -3}
        ).status_code == 400

    @pytest.mark.parametrize("model", ["sonnet", "opus", "fable"])
    def test_model_overrides_persisted_coding_model(
        self, webapp_client, _bypass_gate, _spawn, model
    ):
        """#505: the dispatch bar's selector governs one-tap starts too."""
        client, _, overrides = webapp_client
        (overrides["tmp_projects_dir"] / "myrepo").mkdir()
        client.post(
            "/api/board/issues/start",
            json={"repo": "myrepo", "number": 9, "mode": "start",
                  "model": model},
        )
        assert f"--model {model}" in _spawn["flags"]
        assert _spawn["flags"].endswith(' "/issue-start 9"')
        assert _spawn["agent"] == "claude"

    def test_absent_model_keeps_persisted_coding_model(
        self, webapp_client, _bypass_gate, _spawn
    ):
        """No ``model`` (stale-cache client) → legacy behaviour: the
        persisted Coding model (opus in the test config), unchanged."""
        client, _, overrides = webapp_client
        (overrides["tmp_projects_dir"] / "myrepo").mkdir()
        client.post(
            "/api/board/issues/start",
            json={"repo": "myrepo", "number": 9, "mode": "start"},
        )
        assert "--model opus" in _spawn["flags"]
        assert _spawn["agent"] == "claude"

    def test_explicit_codex_model_starts_with_positional_prompt(
        self, webapp_client, _bypass_gate, _spawn, monkeypatch
    ):
        """#845: an exact Codex model carries shared flags and the same
        server-built ``/issue-*`` positional prompt appended (Codex takes
        ``codex [OPTIONS] [PROMPT]`` like claude)."""
        from app.webapp.routers.board import board_spawn
        monkeypatch.setattr(
            board_spawn.agents, "is_installed", lambda a: a == "codex"
        )
        client, _, overrides = webapp_client
        (overrides["tmp_projects_dir"] / "myrepo").mkdir()
        resp = client.post(
            "/api/board/issues/start",
            json={"repo": "myrepo", "number": 7, "mode": "yolo",
                  "model": "codex:gpt-5.6-sol"},
        )
        assert resp.status_code == 200
        assert _spawn["agent"] == "codex" and _spawn["kind"] == "pty"
        assert "model_reasoning_effort=" in _spawn["flags"]
        assert "--model gpt-5.6-sol" in _spawn["flags"]
        assert _spawn["flags"].endswith(' "/issue-yolo 7"')

    def test_gpt56_without_codex_installed_400s(
        self, webapp_client, _bypass_gate, _spawn, monkeypatch
    ):
        from app.webapp.routers.board import board_spawn
        monkeypatch.setattr(
            board_spawn.agents, "is_installed", lambda a: False
        )
        client, _, overrides = webapp_client
        (overrides["tmp_projects_dir"] / "myrepo").mkdir()
        resp = client.post(
            "/api/board/issues/start",
            json={"repo": "myrepo", "number": 7, "mode": "start",
                  "model": "codex:gpt-5.6-sol"},
        )
        assert resp.status_code == 400
        assert "not installed" in resp.json()["detail"]
        assert not _spawn

    def test_unknown_model_400s(self, webapp_client, _bypass_gate, _spawn):
        client, _, overrides = webapp_client
        (overrides["tmp_projects_dir"] / "myrepo").mkdir()
        resp = client.post(
            "/api/board/issues/start",
            json={"repo": "myrepo", "number": 7, "mode": "start",
                  "model": "haiku"},
        )
        assert resp.status_code == 400
        assert "unknown model" in resp.json()["detail"]
        assert not _spawn

    def test_unknown_repo_is_404(self, webapp_client, _bypass_gate, _spawn):
        client, _, _ = webapp_client
        resp = client.post(
            "/api/board/issues/start",
            json={"repo": "not-checked-out", "number": 1, "mode": "start"},
        )
        assert resp.status_code == 404

    def test_title_auto_names_the_spawned_session(
        self, webapp_client, _bypass_gate, _spawn
    ):
        """#467: a Board start carrying the issue title renames the spawned
        session after it, via the #458 manual-override path (a launcher-side
        ``manual_title`` set — no PTY typing, so no readiness wait)."""
        client, _, overrides = webapp_client
        (overrides["tmp_projects_dir"] / "myrepo").mkdir()
        resp = client.post(
            "/api/board/issues/start",
            json={
                "repo": "myrepo", "number": 42, "mode": "start",
                "title": "Board tab: auto-name a started session",
            },
        )
        assert resp.status_code == 200
        assert '--name "Board tab: auto-name a started session"' in _spawn["flags"]
        overrides["session"].rename.assert_called_once_with(
            8446, "spawned-1", "Board tab: auto-name a started session"
        )

    def test_unsafe_title_remains_launcher_only(
        self, webapp_client, _bypass_gate, _spawn
    ):
        """A shell-sensitive issue title never reaches a native CLI flag."""
        client, _, overrides = webapp_client
        (overrides["tmp_projects_dir"] / "myrepo").mkdir()
        title = "docs & release"
        resp = client.post(
            "/api/board/issues/start",
            json={"repo": "myrepo", "number": 42, "mode": "start", "title": title},
        )
        assert resp.status_code == 200
        assert "--name" not in _spawn["flags"]
        overrides["session"].rename.assert_called_once_with(8446, "spawned-1", title)

    def test_codex_title_remains_launcher_only(
        self, webapp_client, _bypass_gate, _spawn, monkeypatch
    ):
        """Codex exposes no verified spawn-time session-name interface."""
        from app.webapp.routers.board import board_spawn

        monkeypatch.setattr(
            board_spawn.agents, "is_installed", lambda agent: agent == "codex"
        )
        client, _, overrides = webapp_client
        (overrides["tmp_projects_dir"] / "myrepo").mkdir()
        resp = client.post(
            "/api/board/issues/start",
            json={
                "repo": "myrepo", "number": 42, "mode": "start",
                "model": "codex:gpt-6-luna", "title": "Codex title",
            },
        )
        assert resp.status_code == 200
        assert "--name" not in _spawn["flags"]
        overrides["session"].rename.assert_called_once_with(
            8446, "spawned-1", "Codex title"
        )

    def test_blank_title_skips_rename(
        self, webapp_client, _bypass_gate, _spawn
    ):
        """No title (or whitespace-only) → no rename call; the session keeps
        its automatic title precedence."""
        client, _, overrides = webapp_client
        (overrides["tmp_projects_dir"] / "myrepo").mkdir()
        resp = client.post(
            "/api/board/issues/start",
            json={"repo": "myrepo", "number": 42, "mode": "start", "title": "   "},
        )
        assert resp.status_code == 200
        overrides["session"].rename.assert_not_called()

    def test_rename_failure_does_not_fail_the_launch(
        self, webapp_client, _bypass_gate, _spawn
    ):
        """A rename error is best-effort — the launch still succeeds (#467)."""
        client, _, overrides = webapp_client
        (overrides["tmp_projects_dir"] / "myrepo").mkdir()
        overrides["session"].rename.side_effect = (
            overrides["session"].SessionHostError("boom", 502)
        )
        resp = client.post(
            "/api/board/issues/start",
            json={
                "repo": "myrepo", "number": 42, "mode": "yolo",
                "title": "some issue title",
            },
        )
        assert resp.status_code == 200
        assert resp.json()["session"]["session_id"] == "spawned-1"


class TestIssueStartEffort:
    """A dispatch's per-launch ``effort`` overrides the Coding tab's per-model
    effort, 400s when the model does not offer it, and is echoed only off the
    built command line."""

    _spawn = TestIssueStart._spawn

    def _start(self, client, overrides, **extra):
        (overrides["tmp_projects_dir"] / "myrepo").mkdir(exist_ok=True)
        return client.post("/api/board/issues/start", json={
            "repo": "myrepo", "number": 9, "mode": "start", **extra})

    def test_effort_overrides_the_saved_per_model_effort_and_is_echoed(
        self, webapp_client, _bypass_gate, _spawn
    ):
        client, _, overrides = webapp_client
        client.post("/api/config", json={"claude_model_efforts": {"opus": "low"}})
        resp = self._start(client, overrides, model="claude:opus", effort="high")
        assert resp.status_code == 200
        assert "--model opus --effort high" in _spawn["flags"]
        assert resp.json()["effort"] == "high"

    def test_absent_effort_builds_the_same_command_and_echoes_nothing(
        self, webapp_client, _bypass_gate, _spawn
    ):
        from src.launching.flags import build_claude_flags
        client, app, overrides = webapp_client
        resp = self._start(client, overrides)
        assert _spawn["flags"] == build_claude_flags(app.state.webapp_config) + ' "/issue-start 9"'
        assert "effort" not in resp.json()

    def test_effort_applies_to_the_persisted_model_when_none_is_sent(
        self, webapp_client, _bypass_gate, _spawn
    ):
        client, _, overrides = webapp_client
        assert self._start(client, overrides, effort="XHigh").json()["effort"] == "xhigh"
        assert "--model opus --effort xhigh" in _spawn["flags"]

    @pytest.mark.parametrize("effort", ["ultra", "off", 3])
    def test_an_effort_the_model_does_not_offer_is_a_400_naming_the_allowed(
        self, webapp_client, _bypass_gate, _spawn, effort
    ):
        client, _, overrides = webapp_client
        resp = self._start(client, overrides, model="claude:opus", effort=effort)
        assert resp.status_code == 400
        if isinstance(effort, str):
            assert resp.json()["detail"].endswith("allowed: low, medium, high, xhigh, max")
        assert not _spawn

    def test_codex_effort_rides_the_reasoning_config(
        self, webapp_client, _bypass_gate, _spawn, monkeypatch
    ):
        from app.webapp.routers.board import board_spawn
        monkeypatch.setattr(board_spawn.agents, "is_installed", lambda a: True)
        client, _, overrides = webapp_client
        resp = self._start(client, overrides, model="codex:gpt-5.6-sol", effort="ultra")
        assert "-c model_reasoning_effort=ultra" in _spawn["flags"]
        assert resp.json()["effort"] == "ultra"


class TestIssueStartBrief:
    """#1114: an optional dispatch brief rides the launch command as a
    launcher-generated ``--brief <path>`` — never as client text."""

    _spawn = TestIssueStart._spawn

    @pytest.fixture(autouse=True)
    def _briefs_dir(self, tmp_path, monkeypatch):
        from src.chief.lanes import dispatch_brief
        d = tmp_path / "briefs"
        monkeypatch.setattr(dispatch_brief, "BRIEFS_DIR", d)
        return d

    def _start(self, client, overrides, **extra):
        (overrides["tmp_projects_dir"] / "myrepo").mkdir(exist_ok=True)
        return client.post(
            "/api/board/issues/start",
            json={"repo": "myrepo", "number": 42, "mode": "yolo", **extra},
        )

    def test_hostile_brief_never_reaches_the_command_line(
        self, webapp_client, _bypass_gate, _spawn, _briefs_dir
    ):
        client, _, overrides = webapp_client
        brief = 'ship it"; rm -rf / & echo "pwned\nsecond line ^| %PATH% `x`'
        resp = self._start(client, overrides, brief=brief)
        assert resp.status_code == 200
        flags = _spawn["flags"]
        tail = re.search(r' "/issue-yolo 42 --brief ([^"]+)"$', flags)
        assert tail, flags
        path = Path(tail.group(1))
        assert re.fullmatch(r"[0-9a-f]{32}\.md", path.name)
        assert path.parent == _briefs_dir
        assert re.fullmatch(r"[A-Za-z0-9:/._-]+", tail.group(1))
        for fragment in ('rm -rf', 'pwned', '\n', '^|', '%PATH%', 'ship it'):
            assert fragment not in flags
        assert path.read_text(encoding="utf-8") == brief
        assert resp.json()["launched"] == f"/issue-yolo 42 --brief {tail.group(1)}"

    def test_null_brief_is_absent(self, webapp_client, _bypass_gate, _spawn, _briefs_dir):
        client, _, overrides = webapp_client
        assert self._start(client, overrides, brief=None).status_code == 200
        assert _spawn["flags"].endswith(' "/issue-yolo 42"')
        assert not _briefs_dir.exists()

    @pytest.mark.parametrize(
        "brief,detail",
        [
            ("", "brief is empty"),
            ("  \n\t ", "brief is empty"),
            (123, "brief must be a string"),
            ("x" * 20_001, "brief too large: 20001 chars (max 20000)"),
        ],
        ids=["empty", "whitespace", "not-a-string", "oversize"],
    )
    def test_bad_brief_400s_before_spawning(
        self, webapp_client, _bypass_gate, _spawn, _briefs_dir, brief, detail
    ):
        client, _, overrides = webapp_client
        resp = self._start(client, overrides, brief=brief)
        assert resp.status_code == 400
        assert resp.json()["detail"] == detail
        assert not _spawn
        assert not _briefs_dir.exists()

    def test_failed_spawn_discards_its_brief(
        self, webapp_client, _bypass_gate, monkeypatch, _briefs_dir
    ):
        from app.webapp.routers.board import board as board_router

        def boom(*a, **k):
            raise OSError("no such executable")

        monkeypatch.setattr(board_router, "spawn_claude_session", boom)
        client, _, overrides = webapp_client
        resp = self._start(client, overrides, brief="scope: just #42")
        assert resp.status_code == 400
        assert list(_briefs_dir.glob("*.md")) == []

    def test_audit_records_size_never_content(
        self, webapp_client, _bypass_gate, _spawn
    ):
        from app.webapp.routers.board import board as board_router
        client, _, overrides = webapp_client
        brief = "SECRET-SCOPE-MARKER only #42"
        assert self._start(client, overrides, brief=brief).status_code == 200
        call = board_router.audit.audit_event.call_args
        assert call.kwargs["brief_chars"] == len(brief)
        assert "SECRET-SCOPE-MARKER" not in repr(board_router.audit.mock_calls)


# ---------------------------------------------- chief-managed marking (#474)
#
# `start_issue` is the path chief actually calls over loopback -- never
# through `chief_ops.py dispatch`'s own CLI-side marking, so without this
# the worker it spawns never got a `chief-managed.json` entry. Gated on a
# live chief PTY session being present so a human driving the Board on this
# same machine never gets their own dispatch marked.


class TestChiefManagedMarking:

    @pytest.fixture
    def _spawn(self, webapp_client, monkeypatch):
        from app.webapp.routers.board import board as board_router
        captured: dict = {}

        def fake_spawn(project_dir, name, flags, port, kind, agent, rows, cols,
                       history_lines=None):
            captured.update(name=name)
            return {"session_id": "spawned-1", "kind": "pty", "name": name}

        monkeypatch.setattr(board_router, "spawn_claude_session", fake_spawn)
        return captured

    @pytest.fixture
    def _fleet_config_repo(self, webapp_client):
        """A resolvable ``fleet-config`` project dir with a fake venv python
        and `chief_managed.py`, so `_resolve_repo_entry` + the two
        `.exists()` checks in `_mark_chief_managed` succeed without ever
        really invoking a subprocess (`subprocess.run` is faked below)."""
        _, _, overrides = webapp_client
        repo = overrides["tmp_projects_dir"] / "fleet-config"
        (repo / ".venv" / "Scripts").mkdir(parents=True)
        (repo / ".venv" / "Scripts" / "python.exe").touch()
        (repo / "skills" / "_lib").mkdir(parents=True)
        (repo / "skills" / "_lib" / "chief_managed.py").touch()
        return repo

    @pytest.fixture
    def _fake_run(self, monkeypatch):
        from app.webapp.routers.board import board_chief
        calls: list = []

        def fake_run(cmd, **kwargs):
            calls.append(cmd)
            return MagicMock(returncode=0)

        monkeypatch.setattr(board_chief.subprocess, "run", fake_run)
        return calls

    def _set_live_sessions(self, overrides, sessions):
        overrides["session"].list_sessions.return_value = sessions

    @pytest.fixture
    def _mirror_asked(self, monkeypatch):
        """Each launch that got as far as the PC-window decision (#1283).
        The probe answers no, so no window is ever spawned by a test."""
        from app.webapp.routers import _helpers
        asked: list = []
        monkeypatch.setattr(
            _helpers, "should_mirror_to_pc",
            lambda show, request, body: asked.append(dict(body)) or False,
        )
        return asked

    def test_marks_when_chief_alive_and_loopback(
        self, webapp_client, _bypass_gate, _spawn, _fleet_config_repo, _fake_run,
        _mirror_asked,
    ):
        client, _, overrides = webapp_client
        (overrides["tmp_projects_dir"] / "myrepo").mkdir()
        self._set_live_sessions(overrides, [
            {"session_id": "chief-1", "kind": "pty", "alive": True, "label": "chief"},
        ])
        resp = client.post(
            "/api/board/issues/start",
            json={"repo": "myrepo", "number": 42, "mode": "start"},
        )
        assert resp.status_code == 200
        assert len(_fake_run) == 1
        cmd = _fake_run[0]
        assert cmd[2:] == ["mark", "spawned-1", "myrepo", "42"]
        assert cmd[0].endswith("python.exe")
        assert cmd[1].endswith("chief_managed.py")
        # #1283: `chief_ops.py dispatch` lands here, and opens no PC window.
        assert _mirror_asked == []
        # the owner's own ▶ from a browser still gets the usual rule.
        resp = client.post(
            "/api/board/issues/start",
            json={"repo": "myrepo", "number": 43, "mode": "start", "in_page": True},
        )
        assert resp.status_code == 200
        assert [b.get("in_page") for b in _mirror_asked] == [True]

    def test_does_not_mark_without_a_live_chief_session(
        self, webapp_client, _bypass_gate, _spawn, _fleet_config_repo, _fake_run,
        _mirror_asked,
    ):
        client, _, overrides = webapp_client
        (overrides["tmp_projects_dir"] / "myrepo").mkdir()
        self._set_live_sessions(overrides, [])  # no chief session alive
        resp = client.post(
            "/api/board/issues/start",
            json={"repo": "myrepo", "number": 42, "mode": "start"},
        )
        assert resp.status_code == 200
        assert _fake_run == []
        # No chief behind it: the usual PC-window rule still decides.
        assert len(_mirror_asked) == 1

    def test_marking_failure_does_not_fail_the_launch(
        self, webapp_client, _bypass_gate, _spawn, _fleet_config_repo, monkeypatch,
    ):
        """Mirrors `test_rename_failure_does_not_fail_the_launch` -- a
        subprocess error while marking is best-effort, never fatal to the
        dispatch (matches `chief_ops.py cmd_dispatch`'s own try/except)."""
        from app.webapp.routers.board import board_chief

        def raising_run(cmd, **kwargs):
            raise OSError("boom")

        monkeypatch.setattr(board_chief.subprocess, "run", raising_run)
        client, _, overrides = webapp_client
        (overrides["tmp_projects_dir"] / "myrepo").mkdir()
        self._set_live_sessions(overrides, [
            {"session_id": "chief-1", "kind": "pty", "alive": True, "label": "chief"},
        ])
        resp = client.post(
            "/api/board/issues/start",
            json={"repo": "myrepo", "number": 42, "mode": "start"},
        )
        assert resp.status_code == 200
        assert resp.json()["session"]["session_id"] == "spawned-1"

    # #1579: a chief-dispatched lane is named after its issue, not after the
    # launch command the first-prompt capture would otherwise read.

    def _dispatch(self, webapp_client, monkeypatch, *, chief: bool, cached,
                  body_extra=None):
        from src.clients import github as github_client

        client, _, overrides = webapp_client
        (overrides["tmp_projects_dir"] / "myrepo").mkdir(exist_ok=True)
        monkeypatch.setattr(
            github_client, "snapshot", lambda: {"issues": cached}
        )
        self._set_live_sessions(overrides, [
            {"session_id": "chief-1", "kind": "pty", "alive": True,
             "label": "chief"},
        ] if chief else [])
        resp = client.post(
            "/api/board/issues/start",
            json={"repo": "myrepo", "number": 42, "mode": "start",
                  **(body_extra or {})},
        )
        assert resp.status_code == 200
        return overrides["session"].rename

    _CACHED = [
        {"repo": "other", "number": 42, "title": "Wrong repo"},
        {"repo": "MyRepo", "number": 42, "title": "Stop: vendored recipe"},
    ]

    def test_chief_dispatch_is_named_repo_number_and_cached_title(
        self, webapp_client, _bypass_gate, _spawn, _fleet_config_repo,
        _fake_run, _mirror_asked, monkeypatch,
    ):
        rename = self._dispatch(
            webapp_client, monkeypatch, chief=True, cached=self._CACHED)
        rename.assert_called_once_with(
            8446, "spawned-1", "myrepo#42 Stop: vendored recipe")

    def test_chief_dispatch_without_a_cached_title_falls_back_to_repo_number(
        self, webapp_client, _bypass_gate, _spawn, _fleet_config_repo,
        _fake_run, _mirror_asked, monkeypatch,
    ):
        rename = self._dispatch(
            webapp_client, monkeypatch, chief=True, cached=[])
        rename.assert_called_once_with(8446, "spawned-1", "myrepo#42")

    def test_manual_start_keeps_todays_naming(
        self, webapp_client, _bypass_gate, _spawn, _fleet_config_repo,
        _fake_run, _mirror_asked, monkeypatch,
    ):
        # No chief alive: no title -> no rename at all; a title -> the title.
        rename = self._dispatch(
            webapp_client, monkeypatch, chief=False, cached=self._CACHED)
        rename.assert_not_called()
        rename = self._dispatch(
            webapp_client, monkeypatch, chief=False, cached=self._CACHED,
            body_extra={"title": "Card title"})
        rename.assert_called_once_with(8446, "spawned-1", "Card title")


class TestGrokAutoSwitch:
    """A Sonnet start runs on Grok near Claude's weekly pace, toggle on only."""

    _spawn = TestIssueStart._spawn

    @pytest.fixture
    def _grok(self, webapp_client, monkeypatch, tmp_path):
        import time

        from app.webapp.routers.board import board as board_router
        client, _, overrides = webapp_client
        project = overrides["tmp_projects_dir"] / "myrepo"
        project.mkdir()
        home = tmp_path / "grok-home"
        home.mkdir()
        (home / "trusted_folders.toml").write_text(
            f"[folders.'{project}']\ntrusted = true\n",
            encoding="utf-8")
        monkeypatch.setenv("GROK_HOME", str(home))
        monkeypatch.setattr(board_router.agents, "is_installed", lambda a: True)
        state = {"used": 47}
        # Half the week gone: pace 50.
        monkeypatch.setattr(board_router, "read_quota_lines", lambda cfg: [{
            "harness": "claude", "state": "available", "stale": False,
            "weekly": {"used_percentage": state["used"],
                       "resets_at": time.time() + 3.5 * 86400,
                       "duration_minutes": 10080},
        }])
        rename = MagicMock()
        monkeypatch.setattr(board_router.session_client, "rename", rename)
        assert client.post("/api/config", json={"grok_auto_switch": True}).status_code == 200
        return client, state, home, rename

    def _start(self, client, model="claude:sonnet"):
        return client.post("/api/board/issues/start", json={
            "repo": "myrepo", "number": 5, "mode": "start", "model": model,
            "title": "Card"}).json()

    def test_sonnet_near_pace_launches_grok_and_says_so(self, _bypass_gate, _spawn, _grok):
        client, _, _, rename = _grok
        body = self._start(client)
        assert _spawn["agent"] == "grok"
        assert body["auto_switch"]["outcome"] == "switched"
        assert body["auto_switch"]["launched"] == "grok:grok-4.7"
        assert body["auto_switch"]["week_pace_pct"] == 50
        rename.assert_called_once_with(8446, "spawned-1", "Card · Grok fallback")

    def test_under_pace_opus_and_toggle_off_stay_on_claude(self, _bypass_gate, _spawn, _grok):
        client, state, _, _ = _grok
        assert self._start(client, "claude:opus")["auto_switch"] is None
        assert _spawn["agent"] == "claude"
        state["used"] = 30
        assert self._start(client)["auto_switch"]["reason"] == "claude_under_pace"
        assert _spawn["agent"] == "claude"
        client.post("/api/config", json={"grok_auto_switch": False})
        state["used"] = 99
        assert self._start(client)["auto_switch"] is None
        assert _spawn["agent"] == "claude"

    def test_effort_grok_offers_rides_the_switch_and_one_it_lacks_is_dropped(
        self, _bypass_gate, _spawn, _grok
    ):
        client = _grok[0]
        body = client.post("/api/board/issues/start", json={
            "repo": "myrepo", "number": 5, "model": "claude:sonnet", "effort": "medium"}).json()
        assert "--reasoning-effort medium" in _spawn["flags"] and body["effort"] == "medium"
        body = client.post("/api/board/issues/start", json={
            "repo": "myrepo", "number": 5, "model": "claude:sonnet", "effort": "xhigh"}).json()
        assert _spawn["agent"] == "grok" and "xhigh" not in _spawn["flags"]
        assert "effort" not in body

    def test_untrusted_repo_skips_with_a_reason(self, _bypass_gate, _spawn, _grok):
        client, _, home, _ = _grok
        (home / "trusted_folders.toml").write_text("[folders]\n", encoding="utf-8")
        body = self._start(client)
        assert _spawn["agent"] == "claude"
        assert body["auto_switch"]["outcome"] == "skipped"
        assert body["auto_switch"]["reason"] == "repo_not_trusted_by_grok"


class TestAntigravityDispatch:
    """``agy:<family>`` starts an unattended Antigravity lane from the issue-start route."""

    _spawn = TestIssueStart._spawn

    @pytest.fixture
    def _agy(self, webapp_client, monkeypatch):
        from app.webapp.routers.board import board as board_router
        from app.webapp.routers.board import board_spawn
        client, _, overrides = webapp_client
        (overrides["tmp_projects_dir"] / "myrepo").mkdir()
        monkeypatch.setattr(board_spawn.agents, "is_installed", lambda a: True)
        monkeypatch.setattr(board_spawn.agy_models, "last_error", lambda: "")
        monkeypatch.setattr(board_spawn.agy_models, "antigravity_specs", lambda *, refresh=True: {
            "gemini-4-neon": {"label": "Neon", "efforts": ("high", "xhigh"), "available": True}})
        monkeypatch.setattr(board_router.session_client, "rename", MagicMock())
        return client

    def _start(self, client, **extra):
        return client.post("/api/board/issues/start", json={
            "repo": "myrepo", "number": 5, "model": "agy:gemini-4-neon", **extra})

    def test_launches_an_unattended_agy_lane_that_runs_issue_start(self, _bypass_gate, _spawn, _agy, _pty):
        resp = self._start(_agy, effort="xhigh")
        assert resp.status_code == 200 and resp.json()["effort"] == "xhigh"
        assert _spawn["agent"] == "antigravity"
        assert _spawn["flags"].startswith(
            "--remote-control --model gemini-4-neon --effort xhigh --dangerously-skip-permissions")
        # agy drops ``-i`` under --remote-control, so the line is typed instead.
        assert "-i" not in _spawn["flags"].split() and "/issue-start" not in _spawn["flags"]

    def test_an_unknown_model_or_effort_is_a_400_and_spawns_nothing(self, _bypass_gate, _spawn, _agy):
        assert self._start(_agy, model="agy:gemini-9").status_code == 400
        assert self._start(_agy, effort="max").status_code == 400
        assert "agent" not in _spawn

    @pytest.fixture
    def _pty(self, _agy, monkeypatch, tmp_path):
        """A fake agy lane that swallows input until its Remote Control card is printed."""
        import threading
        import time

        from app.webapp.routers.board import board_spawn

        for name, value in {
            "DISPATCH_SETTLE_S": 0.0, "DISPATCH_POLL_S": 0.01, "PTY_QUIESCENT_STABLE_S": 0.05,
            "PTY_QUIESCENT_POLL_S": 0.01, "AGY_CARD_CAP_S": 2.0, "LAUNCH_ACTIVE_S": 0.05,
            "LAUNCH_CONFIRM_CAP_S": 0.4, "LAUNCH_CONFIRM_POLL_S": 0.02,
        }.items():
            monkeypatch.setattr(board_spawn, name, value)
        card = tmp_path / "lane.transcript"
        monkeypatch.setattr(board_spawn.audit, "transcript_path", lambda sid: card)

        class Lane:
            sent: list = []
            stopped: list = []
            taking = False
            drop_first = 0
            last_output_at = time.time()

            def get(self, port, sid):
                if self.taking:
                    self.last_output_at = time.time()
                return {"alive": True, "output_chars": 10, "composer_dirty": False,
                        "last_output_at": self.last_output_at}

            def send(self, port, sid, data, submit=True):
                self.sent.append(data)
                if card.exists() and len(self.sent) > self.drop_first:
                    self.taking = True
                return {"delivered": True}

        lane = Lane()
        lane.sent, lane.stopped = [], []
        monkeypatch.setattr(board_spawn.session_client, "get_session", lane.get)
        monkeypatch.setattr(board_spawn.session_client, "send_input", lane.send)
        monkeypatch.setattr(
            board_spawn.session_client, "stop", lambda port, sid, mode: lane.stopped.append(mode))
        # The card prints a moment after the spawn, as agy's does.
        threading.Timer(0.3, lambda: card.write_text(
            "Remote control on for this session.\nOpen https://antigravity.google.com/r/"
            "cc720a56-0a81-4622-a65b-431ad99b00ef-v2 on another device to take over.")).start()
        return lane

    def test_the_launch_line_waits_for_the_card_and_starts_the_turn(
        self, _bypass_gate, _spawn, _agy, _pty
    ):
        resp = self._start(_agy)
        assert resp.status_code == 200
        assert _pty.sent == ["/issue-start 5"] and _pty.taking and not _pty.stopped

    def test_a_dropped_launch_line_is_retried_once(self, _bypass_gate, _spawn, _agy, _pty):
        _pty.drop_first = 1
        assert self._start(_agy).status_code == 200
        assert _pty.sent == ["/issue-start 5"] * 2 and _pty.taking

    def test_a_line_dropped_twice_fails_the_dispatch_and_stops_the_lane(
        self, _bypass_gate, _spawn, _agy, _pty
    ):
        from app.webapp.routers.board import board_spawn

        _pty.drop_first = 2
        resp = self._start(_agy)
        assert (resp.status_code, resp.json()["detail"]) == (502, board_spawn.LAUNCH_LINE_DROPPED)
        assert len(_pty.sent) == 2 and _pty.stopped == ["kill"]


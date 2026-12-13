"""Board spawn helpers (``board_spawn``) — the per-launch model selector and
the readiness wait shared by the issue-start and fleet-chief launch paths.

The free-text dispatch endpoint (#302) that first exercised these is gone
(#1382); the spawn-then-type contract itself is still pinned end to end by
``tests/api/chief/`` (timeout kill, boot-never-quiescent cap) and
``tests/api/board/test_drawer_issue_start.py`` (chief-managed marking, #1283). What those go
through the HTTP routes for, this file reaches directly: the model allowlist
and the readiness edges (a dead session, a session-host that reports no
``output_chars``).
"""

from __future__ import annotations

import asyncio

import pytest
from fastapi import HTTPException

from app.webapp.routers import board_spawn
from src.launching.flags import AGY_CONTEXT_SETTINGS


@pytest.fixture
def _fast_probe(monkeypatch):
    """Shrink the readiness constants so no test ever really waits."""
    monkeypatch.setattr(board_spawn, "DISPATCH_READY_CAP_S", 0.3)
    monkeypatch.setattr(board_spawn, "DISPATCH_SETTLE_S", 0.0)
    monkeypatch.setattr(board_spawn, "DISPATCH_POLL_S", 0.01)


class TestBoardModelResolution:
    """``_agent_and_flags`` validates a Board per-launch model (#500/#505)."""

    def _cfg(self, webapp_client):
        _, app, _ = webapp_client
        return app.state.webapp_config

    def test_rejects_the_legacy_gpt5_6_alias(self, webapp_client):
        """#1004 — ``gpt5.6`` used to be silently rewritten to
        ``gpt-5.6-sol`` here, while both sibling resolvers rejected the
        identical string with a 400. No client, no catalog entry
        (``src/launching/model_catalog.py`` carries only ``gpt-5.6-sol``) and no doc
        referenced it, so the rewrite only made this one route disagree
        with the other two. It now takes the normal unknown-model 400.
        """
        from fastapi import HTTPException

        with pytest.raises(HTTPException) as excinfo:
            board_spawn._agent_and_flags(self._cfg(webapp_client), "gpt5.6")
        assert excinfo.value.status_code == 400
        assert "gpt5.6" in str(excinfo.value.detail)

    def test_still_accepts_the_real_catalog_value(self, webapp_client, monkeypatch):
        """The guard rail: removing the alias must not break the model it
        used to rewrite *to*."""
        monkeypatch.setattr(board_spawn.agents, "is_installed", lambda _: True)
        agent, flags = board_spawn._agent_and_flags(
            self._cfg(webapp_client), "codex:gpt-5.6-sol"
        )
        assert agent == "codex"
        assert "gpt-5.6-sol" in flags

    def test_grok_uses_the_coding_tab_grok_settings(self, webapp_client, monkeypatch):
        monkeypatch.setattr(board_spawn.agents, "is_installed", lambda _: True)
        cfg = self._cfg(webapp_client)
        cfg.grok_permission_mode = "auto"
        cfg.grok_effort = "high"
        agent, flags = board_spawn._agent_and_flags(cfg, "grok:grok-4.7")
        assert agent == "grok"
        assert flags == "--permission-mode bypassPermissions --reasoning-effort high"
        assert flags == board_spawn.build_grok_flags(cfg, unattended=True)
        # The Coding tab keeps the saved mode. Auto still prompts there,
        # and an attended session has someone to answer.
        assert board_spawn.build_grok_flags(cfg) == (
            "--permission-mode auto --reasoning-effort high"
        )

    def test_grok_not_installed_is_a_distinct_400(self, webapp_client, monkeypatch):
        monkeypatch.setattr(board_spawn.agents, "is_installed", lambda _: False)
        with pytest.raises(HTTPException) as excinfo:
            board_spawn._agent_and_flags(self._cfg(webapp_client), "grok:grok-4.7")
        assert excinfo.value.status_code == 400
        assert "Grok Build is not installed" == excinfo.value.detail

    def test_unknown_grok_model_is_unknown_model(self, webapp_client, monkeypatch):
        monkeypatch.setattr(board_spawn.agents, "is_installed", lambda _: True)
        with pytest.raises(HTTPException) as excinfo:
            board_spawn._agent_and_flags(self._cfg(webapp_client), "grok:grok-9")
        assert excinfo.value.status_code == 400
        assert excinfo.value.detail == "unknown model: grok:grok-9"


class TestAwaitDispatchReady:

    def _host(self, monkeypatch, info):
        calls = []

        def fake_get(port, sid):
            calls.append((port, sid))
            return info

        monkeypatch.setattr(board_spawn.session_client, "get_session", fake_get)
        return calls

    def test_dead_session_504s_without_typing_into_it(
        self, _fast_probe, monkeypatch
    ):
        self._host(monkeypatch, {"alive": False})
        with pytest.raises(HTTPException) as excinfo:
            asyncio.run(board_spawn._await_dispatch_ready(8446, "s-1"))
        assert excinfo.value.status_code == 504
        assert "died" in excinfo.value.detail

    def test_missing_output_chars_fails_fast_with_502(
        self, _fast_probe, monkeypatch
    ):
        """No ``output_chars`` is unknown, not ready: refuse at once rather
        than type after a guessed grace."""
        calls = self._host(monkeypatch, {"alive": True})
        with pytest.raises(HTTPException) as excinfo:
            asyncio.run(board_spawn._await_dispatch_ready(8446, "s-1"))
        assert excinfo.value.status_code == 502
        assert "output_chars" in excinfo.value.detail
        assert len(calls) == 1

    def test_no_output_within_the_cap_504s(self, _fast_probe, monkeypatch):
        self._host(monkeypatch, {"alive": True, "output_chars": 0})
        with pytest.raises(HTTPException) as excinfo:
            asyncio.run(board_spawn._await_dispatch_ready(8446, "s-1"))
        assert excinfo.value.status_code == 504
        assert "no output" in excinfo.value.detail


class TestFreeTextDispatchIsGone:
    """#1382: the Add / Build / Yolo endpoint was removed, not just hidden."""

    def test_post_board_dispatch_is_404(self, webapp_client, monkeypatch):
        from src import middleware

        # Loopback, so the answer is the router's own and not the tailnet gate's.
        monkeypatch.setattr(
            middleware.trust, "LOOPBACK_HOSTS",
            frozenset({"testclient", "127.0.0.1", "::1", "localhost"}),
        )
        client, app, _ = webapp_client
        # The 404 alone proves little (the old route also 404'd an unknown
        # repo), so pin that no route answers the path at all.
        assert "/api/board/dispatch" not in {
            getattr(r, "path", None) for r in app.routes
        }
        resp = client.post(
            "/api/board/dispatch",
            json={"repo": "x", "goal": "g", "mode": "add"},
        )
        assert resp.status_code == 404


_AGY_MODELS = (
    "gemini-4-neon-high\tNeon (high)\ngemini-4-neon-xhigh\tNeon (xhigh)\n"
    "gemini-pro-orchestrator-neon\tOrchestrator\n"
)


class TestAntigravityDispatch:
    """``agy:<family>`` launches an unattended Antigravity lane, never a fallback."""

    @pytest.fixture(autouse=True)
    def _catalog(self, monkeypatch):
        monkeypatch.setattr(board_spawn.agents, "is_installed", lambda _: True)
        monkeypatch.setattr(
            board_spawn.agy_models, "antigravity_specs",
            lambda *, refresh=True: board_spawn.agy_models.parse_models(_AGY_MODELS),
        )
        monkeypatch.setattr(board_spawn.agy_models, "last_error", lambda: "")

    def _cfg(self, webapp_client):
        return webapp_client[1].state.webapp_config

    def test_flags_carry_model_effort_and_forced_skip_permissions(self, webapp_client):
        cfg = self._cfg(webapp_client)
        cfg.antigravity_skip_permissions = False
        agent, flags = board_spawn._agent_and_flags(cfg, "agy:gemini-4-neon", "xhigh")
        assert agent == "antigravity"
        assert flags == (
            f"--settings {AGY_CONTEXT_SETTINGS} "
            "--model gemini-4-neon --effort xhigh --dangerously-skip-permissions"
        )
        assert board_spawn.applied_effort(agent, flags, "xhigh") == "xhigh"

    def test_effort_the_family_lacks_is_a_400_naming_the_allowed_ones(self):
        with pytest.raises(HTTPException) as excinfo:
            board_spawn.dispatch_effort("max", "agy:gemini-4-neon", "agy:gemini-4-neon")
        assert excinfo.value.status_code == 400
        assert "allowed: high, xhigh" in excinfo.value.detail

    def test_unknown_family_is_unknown_model(self, webapp_client):
        with pytest.raises(HTTPException) as excinfo:
            board_spawn._agent_and_flags(self._cfg(webapp_client), "agy:gemini-9")
        assert (excinfo.value.status_code, excinfo.value.detail) == (400, "unknown model: agy:gemini-9")

    def test_not_installed_is_a_400_with_no_fallback(self, webapp_client, monkeypatch):
        monkeypatch.setattr(board_spawn.agents, "is_installed", lambda _: False)
        with pytest.raises(HTTPException) as excinfo:
            board_spawn._agent_and_flags(self._cfg(webapp_client), "agy:gemini-4-neon")
        assert (excinfo.value.status_code, excinfo.value.detail) == (
            400, "Antigravity CLI is not installed")

    def test_unreadable_catalog_is_a_400_with_the_reason(self, webapp_client, monkeypatch):
        monkeypatch.setattr(board_spawn.agy_models, "antigravity_specs", lambda *, refresh=True: {})
        monkeypatch.setattr(board_spawn.agy_models, "last_error", lambda: "agy models timed out")
        with pytest.raises(HTTPException) as excinfo:
            board_spawn._agent_and_flags(self._cfg(webapp_client), "agy:gemini-4-neon")
        assert excinfo.value.status_code == 400
        assert "could not be read: agy models timed out" in excinfo.value.detail

    def test_prompt_rides_the_initial_prompt_flag(self):
        assert board_spawn.prompt_argument("antigravity", "/issue-start 5") == '-i "/issue-start 5"'
        assert board_spawn.prompt_argument("grok", "/issue-start 5") == '"/issue-start 5"'
